"""What the owner gives the page: the NVIDIA key, the résumé, and their contacts.

Nothing here is sent before the owner presses the one button; until then the résumé is read by code only.
"""

from __future__ import annotations

import asyncio
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import keyring

from job_automation.candidate.application.service import CandidateIntakeService
from job_automation.candidate.domain.contact_block import private_values
from job_automation.candidate.domain.facts import rights, stated_origin
from job_automation.candidate.domain.identity import likely_name, name_fields
from job_automation.candidate.domain.models import (
    Candidate,
    Location,
    PersonalInfo,
    plausible_person_name,
)
from job_automation.entrypoints.bootstrap import (
    build_intake_container,
    resume_decoder,
    search_country,
)
from job_automation.entrypoints.config import AppSettings
from job_automation.infrastructure.storage.sqlite import private_directory
from job_automation.orchestration.run_context import error_code
from job_automation.shared.countries import NAMES, country_code, country_name
from job_automation.shared.errors import (
    CandidateInvariantError,
    DomainError,
    OwnerNameRequiredError,
    SendReviewRequiredError,
)
from job_automation.shared.llm import LLMUnavailable
from job_automation.tailoring.domain.documents import preview_lines

_KEY_SERVICE: Final = "job-automation"
KEY_REF: Final = "job-automation:nvidia_api_key"
KEY_ENV: Final = "JOB_AGENT_NVIDIA_API_KEY"
_CHROME_PATHS: Final = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    str(Path.home() / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
    "/opt/google/chrome/chrome",
)
_FIELDS: Final = (
    ("name", "Name"), ("email", "Email"), ("phone_number", "Phone"), ("street", "Street"), ("unit", "Unit"),
    ("city", "City"), ("region", "Region"), ("postal_code", "Postal code"), ("country", "Country"),
    ("citizenship", "Citizenship (optional)"),
)  # fmt: skip


class NotAllowed(Exception):
    """A request that cannot be done now. The message is plain text for the owner."""


def plain_error(exc: BaseException) -> str:
    """A short explanation. Only a typed code or the error's type name is shown, never its free text."""
    if isinstance(exc, NotAllowed):
        return str(exc)
    if isinstance(exc, LLMUnavailable):
        return "NVIDIA didn’t answer. Try again in a few minutes."
    code = error_code(exc)
    return f"Something went wrong ({code if ':' in code else type(exc).__name__})."


def chrome_found() -> bool:
    return bool(shutil.which("google-chrome") or shutil.which("google-chrome-stable")) or any(
        Path(path).is_file() for path in _CHROME_PATHS
    )


class KeyHolder:
    """The key lives in the OS password store (or only in this process); the page learns where, never what."""

    def __init__(self) -> None:
        self.where: str | None = None
        if AppSettings().nvidia_api_key.get_secret_value().strip():
            self.where = "environment"
            return
        try:
            saved = keyring.get_password(_KEY_SERVICE, KEY_REF)
        except Exception:  # any keyring backend may be missing or locked
            saved = None
        if saved:
            os.environ[KEY_ENV] = saved
            self.where = "keychain"

    def save(self, key: str) -> None:
        if not (16 <= len(key) <= 256 and key.isascii() and key.isprintable() and " " not in key):
            raise NotAllowed("That doesn’t look like an NVIDIA key. Copy the whole thing and paste it again.")
        os.environ[KEY_ENV] = key
        try:
            keyring.set_password(_KEY_SERVICE, KEY_REF, key)
            self.where = "keychain"
        except Exception:  # no password store on this computer: keep it in memory only
            self.where = "session"


@dataclass(frozen=True, slots=True, repr=False)
class Draft:
    """An uploaded résumé that only code has read so far."""

    data: bytes
    name: str  # empty: the owner has to say it
    info: PersonalInfo
    sent: tuple[str, ...] = ()  # exactly the lines the model would get
    kept: tuple[str, ...] = ()
    releasable: tuple[str, ...] = ()  # the kept lines the owner may send all the same


Ticked = tuple[tuple[str, ...], tuple[str, ...]]  # work lines that stay here, and kept lines that may go


def _plain(line: str) -> str:
    """A résumé line as a person reads it, without markup."""
    return " ".join(words for _, words in preview_lines(line)).lstrip("▪◦‣–\x7f ")


def _rows(lines: tuple[str, ...], may_tick: tuple[str, ...]) -> list[dict[str, Any]]:
    """Each line with what the page shows and what it sends back; a rule or an empty bullet is not shown."""
    return [{"line": line, "shown": _plain(line), "tick": line in may_tick} for line in lines if _plain(line)]


def _country(typed: str) -> str:
    if (code := country_code(typed)) not in NAMES:
        raise NotAllowed("Which country is that? Write it out, like Canada.")
    return code


def _full_name(info: PersonalInfo) -> str:
    return " ".join(filter(None, (info.first_name, info.middle_name, info.last_name)))


def _contacts(info: PersonalInfo) -> list[dict[str, str]]:
    values = {**(info.location or Location()).model_dump(), **info.model_dump(), "name": _full_name(info)}
    return [{"key": key, "label": label, "value": str(values.get(key) or "")} for key, label in _FIELDS]


def personal_info(typed: dict[str, Any]) -> PersonalInfo:
    """The contacts as the owner left them on the page."""
    given = {key: " ".join(str(typed.get(key, "")).split())[:200] or None for key, _ in _FIELDS}
    words = tuple((given.pop("name") or "").split())
    if len(words) < 2 or not all(map(plausible_person_name, words)):
        raise NotAllowed("Add your full name, the way your résumé has it.")
    place = {key: value for key, value in given.items() if key in Location.model_fields}
    place["country"] = country_name(_country(place["country"] or ""))
    citizen = [country_name(_country(part)) for part in (given["citizenship"] or "").split(",") if part.strip()]
    try:
        return PersonalInfo.model_validate({
            **name_fields(words), "email": given["email"], "phone_number": given["phone_number"],
            "citizenship": ", ".join(citizen) or None, "location": Location(**place),
        })  # fmt: skip
    except (CandidateInvariantError, ValueError):
        raise NotAllowed("Take another look at your email and phone.") from None


def _service() -> CandidateIntakeService:
    return build_intake_container(AppSettings()).service


class Owner:
    """The state behind the page's setup steps. One upload at a time, nothing while a search is running."""

    def __init__(self) -> None:
        self.key = KeyHolder()
        self.draft: Draft | None = None
        self.refresh()

    def refresh(self) -> None:
        self.candidate, self.outdated = None, False
        if not (AppSettings().app_data_root / "application.db").is_file():
            return
        container = build_intake_container(AppSettings())
        found = container.service.active_candidate()
        self.candidate = None if found is None or found.needs_resume_review else found
        self.outdated = self.candidate is None and (found is not None or container.repo.has_outdated_profile())

    @property
    def step(self) -> str:
        """The one thing the page asks for now; ``ready`` means nothing."""
        if self.key.where is None:
            return "key"
        if self.draft is not None:
            return "check" if self.draft.name else "name"
        if self.candidate is None:
            return "resume"
        return "ready" if self.candidate.intake_status == "ready" else "check"

    def upload(self, data: bytes) -> None:
        if self.key.where is None:
            raise NotAllowed("Add your NVIDIA key first.")
        try:
            text = resume_decoder(AppSettings()).decode(data)
        except (DomainError, ValueError) as exc:
            if "unsupported_format" in str(exc):
                raise NotAllowed("Pick a PDF, a Word file (.docx) or a text file (.txt or .md).") from None
            raise NotAllowed(f"Couldn’t read that résumé. {plain_error(exc)}") from None
        old = self.candidate.personal_info if self.candidate else PersonalInfo()
        self.draft = draft = Draft(data, "", old)
        for name in filter(None, (_full_name(old), likely_name(text))):  # the owner sees it on the check screen
            try:
                self.draft = self._named(draft, name)
                break
            except NotAllowed:  # not in this résumé
                continue

    def name(self, typed: str) -> None:
        """The name to take out of the résumé, as the owner typed it."""
        if self.draft is None:
            raise NotAllowed("Upload your résumé first.")
        self.draft = self._named(self.draft, typed)

    def _named(self, draft: Draft, typed: str) -> Draft:
        name = " ".join(typed.split())[:120]
        private_directory(AppSettings().app_data_root)
        try:
            asyncio.run(self._ingest(draft.data, name))
        except SendReviewRequiredError as review:  # always, because nobody has checked the lines yet
            found, old = private_values(review.withheld), draft.info
            info = old.model_copy(update={
                **name_fields(tuple(name.split())),
                "email": next(iter(found.emails), old.email),
                "phone_number": next(iter(found.phones), old.phone_number),
                **stated_origin(review.withheld, old),
            })  # fmt: skip
            return Draft(draft.data, name, info, review.sent, review.withheld, review.releasable)
        except OwnerNameRequiredError:
            raise NotAllowed("That name isn’t in your résumé. Write it the way it’s spelled there.") from None
        return draft

    @staticmethod
    async def _ingest(data: bytes, name: str, ticked: Ticked | None = None) -> Candidate:
        return await _service().ingest_and_extract_resume(
            raw_bytes=data, owner_name=name,
            private_lines=ticked[0] if ticked else None, released_lines=ticked[1] if ticked else (),
        )

    def recheck(self, typed: str) -> None:
        """Stop if the lines the owner checked were hidden with another name: this one hides other words."""
        if self.draft and typed.casefold().split() != self.draft.name.casefold().split():
            self.name(typed)
            raise NotAllowed("You changed your name, so it’s now taken out of the lines below. Look at them again, "
                             "tick what you want changed, and press the button once more.")

    def details(self) -> dict[str, Any]:
        """What the check screen and "my details" show."""
        candidate, draft = self.candidate, self.draft
        info = draft.info if draft else candidate.personal_info if candidate else PersonalInfo()
        return {
            "contacts": _contacts(info),
            "sent": _rows(draft.sent, draft.sent) if draft else [],
            "kept": _rows(draft.kept, draft.releasable) if draft else [],
            "location": search_country(candidate) if candidate else "",
            "linkedin": any("linkedin.com/" in text for text in (
                draft.kept if draft else [link.url for link in candidate.links] if candidate else ()
            )),
        }  # fmt: skip

    def ticked(self, form: dict[str, Any]) -> Ticked:
        private, released = (tuple(map(str, form.get(key, ()))) for key in ("private", "released"))
        if not set(private) <= set(self.draft.sent if self.draft else ()):
            raise NotAllowed("The lines below have changed. Look at them again and tick what should stay here.")
        if not set(released) <= set(self.draft.releasable if self.draft else ()):
            raise NotAllowed("That line can’t be sent. It has something personal in it.")
        return private, released

    def change(self, form: dict[str, Any]) -> None:
        """Save changed contacts of a profile that is already in use."""
        if self.step != "ready":
            raise NotAllowed("Finish the résumé step first.")
        asyncio.run(self.save(personal_info(form["contacts"]), ((), ())))

    async def save(self, info: PersonalInfo, ticked: Ticked) -> None:
        """Read the uploaded résumé, if there is one, and store the owner's contacts with it."""
        draft, service = self.draft, _service()
        try:
            if draft is not None:  # Stop cancels it here, and the page still shows the check
                await self._ingest(draft.data, draft.name, ticked)
            service.confirm(info)
            self.draft = None
        finally:
            self.refresh()


def search_terms(title: str, location: str, candidate: Candidate | None) -> tuple[str, str]:
    """The optional title and place typed on the page, checked. Empty means: from the résumé."""
    title, location = title.strip(), location.strip()
    if len(location) > 120 or len(title) > 120 or not (title + location).isprintable():
        raise NotAllowed("That’s too long. A job title and a place are enough.")
    if location:
        parts = [part.strip() for part in location.split(",")]
        if len(parts) not in (1, 3) or parts[-1].upper() not in NAMES:
            raise NotAllowed("Use two letters for the country, like CA, or write Toronto, ON, CA.")
        if parts[-1].upper() not in {right.country_code for right in (rights(candidate) if candidate else ())}:
            raise NotAllowed("It only searches where you live or are a citizen. Both are under “Change my details”.")
    return title, location
