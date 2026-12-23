"""Read a résumé into the profile: the owner's checks in a terminal, and the fields the page asks about."""

from __future__ import annotations

import asyncio
import os
import stat
from collections.abc import Callable, Sequence
from datetime import date
from pathlib import Path
from typing import NamedTuple, TypeVar

import pycountry

from job_automation.candidate.application.service import CandidateIntakeService
from job_automation.candidate.domain.intake import IntakeReviewState
from job_automation.candidate.domain.models import Candidate, PersonalInfo, plausible_person_name
from job_automation.shared.errors import (
    ArtifactSizeLimitError,
    DomainError,
    OwnerNameRequiredError,
    SendReviewRequiredError,
)

_T = TypeVar("_T")


OWNER_NAME_HELP = "Your full name as written in the résumé; asked for when it cannot be read with certainty."
OWNER_NAME_PROMPT = "Your full name, as written in the résumé (it is kept from the model): "


def with_owner_name(run: Callable[[str | None], _T], owner_name: str | None, ask: Callable[[str], str] | None) -> _T:
    """Run a load; when it needs the name and a terminal is there, ask once and run it again."""
    try:
        return run(owner_name)
    except OwnerNameRequiredError:
        if ask is None:
            raise
        try:
            typed = ask(OWNER_NAME_PROMPT).strip()
        except EOFError:
            typed = ""
        if not typed:
            raise
        return run(typed)


SEND_REVIEW_HELP = "Nothing was sent to a model. Run this in a terminal to check what will be sent."
SEND_REVIEW_PROMPT = "Numbers to keep private (2 5), +numbers to send a kept line (+1), Enter to send, q to cancel: "
REPLACED_HELP = (
    "Uploading a new résumé replaces what was read from the old one. Your contact details and answers stay.\n"
    "These entries are replaced, including any change you made to them:"
)
RELEASE_HELP = (
    "A line you release has your name, phone numbers, emails, common postcodes and common ID numbers masked. "
    "Masking goes by patterns and can miss other ID numbers, an address or an unusual spelling: read it first."
)


class Marks(NamedTuple):
    private: tuple[str, ...]  # lines shown as to be sent that the owner keeps back
    released: tuple[str, ...]  # kept lines that the owner lets go


def _shown(line: str) -> str:
    return "".join(char if char.isprintable() else " " for char in line)


def review_send(review: SendReviewRequiredError, ask: Callable[[str], str]) -> Marks | None:
    """Show what stays and what goes; return the owner's choice, or None to cancel. Nothing is preselected."""
    if review.replaced:
        print(f"\n{REPLACED_HELP}")
        for line in review.replaced:
            print(f"      {_shown(line)}")
    print(f"\n{len(review.withheld)} lines are kept on this computer, not sent. Type +number to release one.")
    print(RELEASE_HELP)
    for number, line in enumerate(review.withheld, start=1):
        print(f"  +{number:<3} {_shown(line)}")
    print("\nThis is what will be sent to the model:")
    for number, line in enumerate(review.sent, start=1):
        print(f"{number:4}  {_shown(line)}")
    for link in review.links:
        print(f"      {_shown(link)} (added back on this computer; later requests can carry it)")
    while True:
        try:
            answer = ask(SEND_REVIEW_PROMPT).strip().lower()
        except EOFError:
            return None
        if answer == "q":
            return None
        picked: dict[bool, list[str]] = {False: [], True: []}
        for token in answer.replace(",", " ").split():
            release = token.startswith("+")
            lines, typed = review.withheld if release else review.sent, token.removeprefix("+")
            if not (typed.isdecimal() and 0 < int(typed) <= len(lines)):
                break
            picked[release].append(lines[int(typed) - 1])
        else:
            return Marks(tuple(picked[False]), tuple(picked[True]))
        print("Type numbers from the lists, Enter, or q.")


def with_send_review(
    run: Callable[[Sequence[str] | None, Sequence[str]], _T], ask: Callable[[str], str] | None,
    private_lines: Sequence[str] | None = None, released_lines: Sequence[str] = (),
) -> _T:
    """Run a load; before its first model call the owner checks the lines in this terminal.

    A released line changes what would be sent, so the lines are shown again.
    """
    released = tuple(released_lines)
    while True:
        try:
            return run(private_lines, released)
        except SendReviewRequiredError as review:
            marks = review_send(review, ask) if ask is not None else None
            if marks is None:
                raise
            released += marks.released
            private_lines = None if marks.released else marks.private  # released: show the lines again first


def is_yes(answer: str) -> bool:
    return answer.lower() in ("y", "yes")


def latest_revision(service: CandidateIntakeService) -> int | None:
    state = service.get_active_state()
    return state[0].revision if state is not None else None


def ingest_resume(
    service: CandidateIntakeService,
    raw: bytes,
    filename: str,
    expected_revision: int | None,
    *,
    owner_name: str | None,
    ask: Callable[[str], str] | None,
    private_lines: Sequence[str] | None = None,
    released_lines: Sequence[str] = (),
) -> tuple[Candidate, IntakeReviewState]:
    """Read a résumé into the profile, asking the owner for the name and the lines to send where needed."""
    return with_owner_name(
        lambda name: with_send_review(
            lambda private, released: asyncio.run(
                service.ingest_and_extract_resume(
                    raw_bytes=raw, filename=filename, expected_revision=expected_revision, owner_name=name,
                    private_lines=private, released_lines=released,
                )
            ),
            ask,
            private_lines,
            released_lines,
        ),
        owner_name,
        ask,
    )


_FIELDS: tuple[tuple[str, str], ...] = (
    ("first_name", "First name"),
    ("last_name", "Last name"),
    ("email", "Email"),
    ("phone", "Phone number"),
    ("city", "City"),
    ("country", "Country"),
    ("date_of_birth", "Date of birth (YYYY-MM-DD)"),
    ("region", "Region"),
)
_PERSONAL_ATTR = {
    "first_name": "first_name", "last_name": "last_name", "email": "email",
    "phone": "phone_number", "date_of_birth": "date_of_birth",
}
_KEY_PATH = {
    **{key: f"personal_info.{attr}" for key, attr in _PERSONAL_ATTR.items()},
    "city": "personal_info.location.city", "country": "personal_info.location.country",
    "region": "personal_info.location.region",
}
def _parse_field(key: str, raw: str) -> str | date | None:
    attr = _PERSONAL_ATTR.get(key, key)
    if key == "region":
        text = raw.strip()
        if not text:
            return None
        return text.upper() if len(text) <= 3 else text
    try:
        if key == "city":
            return raw
        if key == "country":
            return str(pycountry.countries.lookup(raw).name)
        if key == "date_of_birth":
            value = date.fromisoformat(raw)
            PersonalInfo.model_validate({"date_of_birth": value})
            return value
        if key in ("first_name", "last_name") and not plausible_person_name(raw):
            raise ValueError("name")
        parsed = getattr(PersonalInfo.model_validate({attr: raw}), attr)
        if isinstance(parsed, str):
            return parsed
    except (DomainError, LookupError, ValueError):
        pass
    raise ValueError(f"{_KEY_PATH[key]}:invalid")


def read_file(path: Path, limit: int) -> bytes:
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK), "rb") as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            raise OSError("intake:invalid_source_file")
        data = source.read(limit + 1)
    if len(data) > limit:
        raise ArtifactSizeLimitError("intake:input_byte_limit")
    return data
