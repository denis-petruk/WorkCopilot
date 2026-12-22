"""Run local résumé intake with private inputs and actionable review output."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import stat
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime
from functools import partial
from pathlib import Path
from typing import Any, NamedTuple, TypeVar, cast

import pycountry
from pydantic import ValidationError

from job_automation.candidate.application.service import CandidateIntakeService
from job_automation.candidate.domain.intake import (
    ConfirmReadyCommand,
    IntakeReviewState,
    ReviewPatchCommand,
    UpfrontPersonalFactsCommand,
)
from job_automation.candidate.domain.models import (
    Candidate,
    CandidateModel,
    Location,
    PersonalInfo,
    WorkAuthorization,
    plausible_person_name,
)
from job_automation.candidate.domain.work_auth import confirmed_authorizations
from job_automation.entrypoints.bootstrap import IntakeContainer, build_intake_container
from job_automation.entrypoints.config import AppSettings
from job_automation.shared.errors import (
    ArtifactSizeLimitError,
    CandidateNotFoundError,
    DomainError,
    OwnerNameRequiredError,
    SendReviewRequiredError,
    StaleRevisionError,
)
from job_automation.skills.domain.models import SkillCatalog

_Command = TypeVar("_Command", bound=CandidateModel)
_T = TypeVar("_T")
_CONTACT_FIELDS = {"email", "phone_number", "date_of_birth"}
_ADDRESS_FIELDS = {"street", "unit", "postal_code"}
_PRIVATE_REVIEW_FIELDS = {
    *(f"personal_info.{field}" for field in _CONTACT_FIELDS),
    *(f"personal_info.location.{field}" for field in _ADDRESS_FIELDS),
    "personal_info.location",
    "application_profile.work_authorizations",
}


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
    "This version reads your résumé again, so these entries are replaced, including any change you made to them:"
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


def save_facts(
    service: CandidateIntakeService,
    candidate: Candidate | None,
    personal: dict[str, object],
    auths: list[WorkAuthorization] | None,
    expected_revision: int | None = None,
) -> Candidate:
    """Save facts the owner typed; ``auths`` None leaves the application profile as it is."""
    if expected_revision is None and candidate is not None:
        expected_revision = candidate.revision
    command: dict[str, object] = {
        "expected_revision": expected_revision, "personal_info": PersonalInfo.model_validate(personal),
    }
    if auths is not None:
        base = candidate.application_profile.model_dump() if candidate is not None else {}
        command["application_profile"] = {**base, "work_authorizations": auths}
    return service.submit_upfront_facts(UpfrontPersonalFactsCommand.model_validate(command))


def _revision(raw: str) -> int:
    value = int(raw)
    if value < 0:
        raise argparse.ArgumentTypeError("expected a non-negative revision")
    return value


def add_commands(actions: Any) -> None:
    """Register the résumé-intake and skill-catalog subcommands on the app's subparser group."""
    for action in ("upfront", "review"):
        entry = actions.add_parser(action, allow_abbrev=False, label="intake")
        source = entry.add_mutually_exclusive_group(required=action == "review")
        source.add_argument("--input-file", type=Path, help="Read a private local JSON file.")
        source.add_argument("--json-stdin", action="store_true", help="Read JSON from stdin.")
        entry.add_argument("--expected-revision", type=_revision)
    ingest = actions.add_parser("ingest", allow_abbrev=False, label="intake")
    ingest.add_argument("--resume-file", type=Path, required=True)
    ingest.add_argument("--name", help=OWNER_NAME_HELP)
    ingest.add_argument("--expected-revision", type=_revision)
    confirm = actions.add_parser("confirm", allow_abbrev=False, label="intake")
    confirm.add_argument("--expected-revision", type=_revision)
    actions.add_parser("profile", allow_abbrev=False, label="intake", help="Enter or update your facts (intake form).")
    gaps = actions.add_parser("gaps", allow_abbrev=False, label="intake", help="Fill the missing intake facts.")
    gaps.add_argument("--expected-revision", type=_revision)
    actions.add_parser("status", allow_abbrev=False, label="intake")
    resolve = actions.add_parser("resolve-skill", allow_abbrev=False, label="intake")
    resolve.add_argument("skill_names", nargs="+")
    resolve.add_argument("--reference-date", type=date.fromisoformat)
    actions.add_parser("catalog-list", allow_abbrev=False, label="intake")
    enrich = actions.add_parser("enrich-skills", allow_abbrev=False, label="intake")
    enrich.add_argument("skill_names", nargs="+")


def read_file(path: Path, limit: int, *, private: bool) -> bytes:
    flags = os.O_RDONLY | os.O_NONBLOCK
    if private:
        flags |= os.O_NOFOLLOW
    with os.fdopen(os.open(path, flags), "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or (private and (info.st_uid != os.getuid() or info.st_mode & 0o077)):
            raise OSError("intake:invalid_source_file")
        data = source.read(limit + 1)
    if len(data) > limit:
        raise ArtifactSizeLimitError("intake:input_byte_limit")
    return data


def _read_command(args: argparse.Namespace, model: type[_Command], limit: int) -> _Command:
    path: Path | None = args.input_file
    data: str | bytes
    if path is not None:
        data = read_file(path, limit, private=True)
    else:
        data = sys.stdin.buffer.read(limit + 1)
        if len(data) > limit:
            raise ArtifactSizeLimitError("intake:input_byte_limit")
    expected_revision: int | None = args.expected_revision
    if expected_revision is not None:
        raw = json.loads(data)
        if not isinstance(raw, dict):
            raise ValueError("intake:expected_json_object")
        fields = cast(dict[str, object], raw)
        supplied = fields.get("expected_revision", expected_revision)
        if type(supplied) is not int or supplied != expected_revision:
            raise ValueError("intake:revision_argument_conflict")
        fields["expected_revision"] = expected_revision
        data = json.dumps(fields)
    return model.model_validate_json(data)


def _show_state(state: tuple[Candidate, IntakeReviewState | None] | None) -> None:
    if state is None:
        print(json.dumps({"candidate": None, "review": None}))
        return
    candidate, review = state
    facts = candidate.model_dump(
        mode="json",
        exclude={
            "personal_info": {**dict.fromkeys(_CONTACT_FIELDS, True), "location": _ADDRESS_FIELDS},
            "application_profile": {"work_authorizations"},
            "confirmed_fields": True,
            "cleared_fields": True,
            "deleted_entity_keys": True,
        },
    )
    review_data = None
    if review is not None:
        review_data = {
            "base_revision": review.base_revision,
            "upfront_facts_reviewed": review.upfront_facts_reviewed,
            "gaps": [
                gap.model_dump(
                    mode="json", exclude={"detail"} if gap.field_key in _PRIVATE_REVIEW_FIELDS else None,
                )
                for gap in review.gaps
            ],
            "ambiguities": [
                item.model_dump(mode="json") for item in review.ambiguities if item.resolution_status == "pending"
            ],
            "conflicts": [
                item.model_dump(
                    mode="json",
                    exclude={"existing_value", "incoming_value"} if item.field_key in _PRIVATE_REVIEW_FIELDS else None,
                )
                for item in review.conflicts if item.resolution_status == "pending"
            ],
        }
    print(json.dumps({"candidate": facts, "review": review_data}))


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
_MAX_TRIES = 3


class _Cancelled(Exception):
    """Input ended before the form was confirmed."""


def _prompt(text: str) -> str:
    try:
        return input(text).strip()
    except EOFError:
        raise _Cancelled from None


def _ask_field(
    label: str, current: str | date | None, parse: Callable[[str], str | date | None],
) -> str | date | None:
    for _ in range(_MAX_TRIES):
        raw = _prompt(f"{label} [{'' if current is None else current}]: ")
        if not raw:
            return current
        if raw == "-":
            return None
        try:
            return parse(raw)
        except (DomainError, ValueError) as error:
            print(f"invalid: {error}", file=sys.stderr)  # a short code, never the typed value
    return current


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


def _ask_yes_no(text: str, *, optional: bool = False) -> bool | None:
    for _ in range(_MAX_TRIES):
        answer = _prompt(text).lower()
        if answer in ("y", "yes", "n", "no"):
            return answer[0] == "y"
        if optional and not answer:
            return None
    raise _Cancelled


def _show_auths(prefix: str, entries: Sequence[WorkAuthorization]) -> None:
    for entry in entries:
        note = " (suggested from your résumé: enter the country to answer)" if entry.source == "resume_default" else ""
        print(f"{prefix} {entry.country_code}: authorized={entry.authorized} "
              f"sponsorship={entry.requires_sponsorship}{note}")


def _ask_work_auths(current: list[WorkAuthorization]) -> list[WorkAuthorization]:
    auths = {entry.country_code: entry for entry in current}
    _show_auths("Current work authorization", current)
    first, bad = True, 0
    while bad < _MAX_TRIES:
        raw = _prompt("Work authorization country (Enter to finish): ")
        if not raw:
            break
        try:
            code = str(pycountry.countries.lookup(raw).alpha_2)
        except LookupError:
            print("invalid: work_authorization.country:unknown", file=sys.stderr)
            bad += 1
            continue
        if first:
            auths, first = {}, False
        auths[code] = WorkAuthorization(
            country_code=code,
            authorized=bool(_ask_yes_no("Authorized to work? [y/n]: ")),
            requires_sponsorship=_ask_yes_no("Needs sponsorship? [y/n/Enter=unknown]: ", optional=True),
            confirmed_at=datetime.now(UTC),
        )
    return list(auths.values())


def _current_values(info: PersonalInfo, location: Location) -> dict[str, str | date | None]:
    return {
        **{key: getattr(info, attr) for key, attr in _PERSONAL_ATTR.items()},
        "city": location.city, "country": location.country, "region": location.region,
    }


def _typed_facts(location: Location, values: dict[str, str | date | None]) -> dict[str, object]:
    """The answers as ``PersonalInfo`` fields; an unasked place field keeps its value."""
    personal: dict[str, object] = {attr: values[key] for key, attr in _PERSONAL_ATTR.items() if key in values}
    if place := {key: values[key] for key in ("city", "country", "region") if key in values}:
        personal["location"] = location.model_copy(update=place)
    return personal


def _run_form(
    service: CandidateIntakeService, keys: Sequence[str], ask_auths: bool, expected_revision: int | None = None,
) -> int:
    state = service.get_active_state()
    candidate = state[0] if state is not None else None
    info = candidate.personal_info if candidate is not None else PersonalInfo()
    location = info.location or Location()
    existing = _current_values(info, location)
    auths = list(candidate.application_profile.work_authorizations) if candidate is not None else []
    values: dict[str, str | date | None] = {}
    try:
        for key, label in _FIELDS:
            if key in keys:
                values[key] = _ask_field(label, existing[key], partial(_parse_field, key))
        if ask_auths:
            auths = _ask_work_auths(auths)
        for key, label in _FIELDS:
            if key in values:
                print(f"{label.split(' (')[0]}: {'' if values[key] is None else values[key]}")
        _show_auths("Work authorization", auths)
        confirmed = is_yes(_prompt("Save? [y/N]: "))
    except _Cancelled:
        confirmed = False
    if not confirmed:
        print("intake: not_saved", file=sys.stderr)
        return 0
    save_facts(
        service, candidate, _typed_facts(location, values), auths if ask_auths else None, expected_revision
    )
    _show_state(service.get_active_state())
    return 0


_FORM_REASONS = ("required_fact_missing", "local_fact_missing")
_GAP_FIELDS = {path: key for key, path in _KEY_PATH.items()}


def _run_interactive_gaps(container: IntakeContainer, expected_revision: int | None) -> int:
    service = container.service
    state = service.get_active_state()
    if state is None:
        raise CandidateNotFoundError("candidate:not_found")
    candidate, review = state
    if expected_revision is not None and candidate.revision != expected_revision:
        raise StaleRevisionError("candidate:stale_revision")
    gaps = review.gaps if review is not None else []
    profile = candidate.application_profile
    ask_auths = not (profile is not None and confirmed_authorizations(profile))
    if not gaps and not ask_auths:
        _show_state(state)
        return 0

    asked = [g for g in gaps if g.field_key in _GAP_FIELDS and g.reason in _FORM_REASONS]
    remaining = [g for g in gaps if g not in asked]
    if remaining:
        print("Remaining pending gaps:", file=sys.stderr)
        for idx, gap in enumerate(remaining, 1):
            print(f"  {idx}. {gap.field_key!r} ({gap.reason!r})", file=sys.stderr)

    missing = {_GAP_FIELDS[g.field_key] for g in asked}
    keys = tuple(key for key, _ in _FIELDS if key in missing)
    return _run_form(service, keys, ask_auths, expected_revision)


def _catalog_json(catalog: SkillCatalog) -> dict[str, object]:
    return {
        "skills": [skill.model_dump(mode="json") for skill in catalog.skills],
        "relations": [relation.model_dump(mode="json") for relation in catalog.relations],
        "enrichment_note": (
            "llm_validated relations (for example FastAPI implies Backend Web APIs) are added by enrich-skills"
        ),
    }


def _active(service: CandidateIntakeService) -> Candidate:
    state = service.get_active_state()
    if state is None:
        raise CandidateNotFoundError("candidate:not_found")
    return state[0]


# Each command returns its exit code, or None to print the saved state afterwards.
def _catalog_list(args: argparse.Namespace, container: IntakeContainer, settings: AppSettings) -> int | None:
    print(json.dumps(_catalog_json(container.skill_service.catalog())))
    return 0


def _resolve_skill(args: argparse.Namespace, container: IntakeContainer, settings: AppSettings) -> int | None:
    candidate = _active(container.service)
    reference_date: date = args.reference_date or date.today()
    results = container.skill_service.resolve(candidate, args.skill_names, reference_date=reference_date)
    print(json.dumps({
        "candidate_id": candidate.candidate_id,
        "reference_date": reference_date.isoformat(),
        "results": [result.model_dump(mode="json") for result in results],
    }))  # fmt: skip
    return 0


def _enrich_skills(args: argparse.Namespace, container: IntakeContainer, settings: AppSettings) -> int | None:
    asyncio.run(container.skill_service.enrich(args.skill_names))
    return _catalog_list(args, container, settings)


def _upfront(args: argparse.Namespace, container: IntakeContainer, settings: AppSettings) -> int | None:
    if args.input_file is None and not args.json_stdin:
        return _run_form(container.service, tuple(key for key, _ in _FIELDS), True, args.expected_revision)
    command = _read_command(args, UpfrontPersonalFactsCommand, settings.max_resume_bytes)
    container.service.submit_upfront_facts(command)
    return None


def _review(args: argparse.Namespace, container: IntakeContainer, settings: AppSettings) -> int | None:
    container.service.apply_review_edits(_read_command(args, ReviewPatchCommand, settings.max_resume_bytes))
    return None


def _ingest(args: argparse.Namespace, container: IntakeContainer, settings: AppSettings) -> int | None:
    path: Path = args.resume_file
    raw = read_file(path, settings.max_resume_bytes, private=False)
    expected = args.expected_revision
    if expected is None:
        expected = latest_revision(container.service)
    ingest_resume(
        container.service, raw, path.name, expected,
        owner_name=args.name, ask=input if sys.stdin.isatty() else None,
    )  # fmt: skip
    return None


def _confirm(args: argparse.Namespace, container: IntakeContainer, settings: AppSettings) -> int | None:
    candidate = _active(container.service)
    revision = args.expected_revision if args.expected_revision is not None else candidate.revision
    container.service.confirm_candidate_ready(
        ConfirmReadyCommand(candidate_id=candidate.candidate_id, expected_revision=revision),
    )
    return None


def _gaps(args: argparse.Namespace, container: IntakeContainer, settings: AppSettings) -> int | None:
    return _run_interactive_gaps(container, args.expected_revision)


_ACTIONS: dict[str, Callable[[argparse.Namespace, IntakeContainer, AppSettings], int | None]] = {
    "catalog-list": _catalog_list,
    "resolve-skill": _resolve_skill,
    "enrich-skills": _enrich_skills,
    "upfront": _upfront,
    "review": _review,
    "ingest": _ingest,
    "confirm": _confirm,
    "gaps": _gaps,
}


def run(args: argparse.Namespace) -> int:
    if args.action == "profile":
        args = argparse.Namespace(action="upfront", input_file=None, json_stdin=False, expected_revision=None)
    try:
        settings = AppSettings()
        container: IntakeContainer = build_intake_container(settings)
        command = _ACTIONS.get(args.action)  # `status` only prints
        if command is not None and (status := command(args, container, settings)) is not None:
            return status
        _show_state(container.service.get_active_state())
    except DomainError as error:
        code = type(error).__name__
        if isinstance(error, OwnerNameRequiredError):
            code = "candidate:owner_name_required (pass --name)"
        elif isinstance(error, SendReviewRequiredError):
            code = f"{error}. {SEND_REVIEW_HELP}"
        print(f"intake: {code}", file=sys.stderr)
        return 1
    except (EOFError, OSError, ValidationError, ValueError):
        print("intake: invalid_input", file=sys.stderr)
        return 1
    return 0

