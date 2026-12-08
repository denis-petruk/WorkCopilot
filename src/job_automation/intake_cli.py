"""Run local résumé intake with private inputs and actionable review output."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import os
import stat
import sys
import warnings
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import NoReturn, TypeVar, cast

from pydantic import ValidationError

from job_automation.bootstrap import IntakeContainer, build_intake_container
from job_automation.candidate.intake_contracts import (
    ConfirmReadyCommand,
    IntakeReviewState,
    ReviewPatchCommand,
    UpfrontPersonalFactsCommand,
)
from job_automation.candidate.models import Candidate, CandidateModel, Location, PersonalInfo
from job_automation.config import AppSettings
from job_automation.shared.errors import (
    ArtifactSizeLimitError,
    CandidateNotFoundError,
    DomainError,
    StaleRevisionError,
)
from job_automation.skills.models import SkillCatalog

_Command = TypeVar("_Command", bound=CandidateModel)
_CONTACT_FIELDS = {"email", "phone_number", "date_of_birth"}
_ADDRESS_FIELDS = {"street", "unit", "postal_code"}
_PRIVATE_REVIEW_FIELDS = {
    *(f"personal_info.{field}" for field in _CONTACT_FIELDS),
    *(f"personal_info.location.{field}" for field in _ADDRESS_FIELDS),
    "personal_info.location",
    "application_profile.work_authorizations",
}


class _PrivateInputParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        # argparse can embed private values from rejected arguments in its error text.
        self.print_usage(sys.stderr)
        self.exit(2, "intake: invalid_arguments\n")


def _revision(raw: str) -> int:
    value = int(raw)
    if value < 0:
        raise argparse.ArgumentTypeError("expected a non-negative revision")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = _PrivateInputParser(
        prog="python -m job_automation.intake_cli", description="Import and review a local résumé.", allow_abbrev=False,
    )
    actions = parser.add_subparsers(dest="action", required=True)
    for action in ("upfront", "review"):
        entry = actions.add_parser(action, allow_abbrev=False)
        source = entry.add_mutually_exclusive_group(required=True)
        source.add_argument("--input-file", type=Path, help="Read a private local JSON file.")
        source.add_argument("--json-stdin", action="store_true", help="Read JSON from stdin.")
        source.add_argument("--prompt", action="store_true", help="Enter JSON with terminal echo disabled.")
        entry.add_argument("--expected-revision", type=_revision)
    ingest = actions.add_parser("ingest", allow_abbrev=False)
    ingest.add_argument("--resume-file", type=Path, required=True)
    ingest.add_argument("--expected-revision", type=_revision)
    confirm = actions.add_parser("confirm", allow_abbrev=False)
    confirm.add_argument("--expected-revision", type=_revision, required=True)
    gaps = actions.add_parser("gaps", allow_abbrev=False)
    gaps.add_argument("--expected-revision", type=_revision)
    actions.add_parser("status", allow_abbrev=False)
    resolve = actions.add_parser("resolve-skill", allow_abbrev=False)
    resolve.add_argument("skill_names", nargs="+")
    resolve.add_argument("--reference-date", type=date.fromisoformat)
    actions.add_parser("catalog-list", allow_abbrev=False)
    enrich = actions.add_parser("enrich-skills", allow_abbrev=False)
    enrich.add_argument("skill_names", nargs="+")
    return parser


def _read_file(path: Path, limit: int, *, private: bool) -> bytes:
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
        data = _read_file(path, limit, private=True)
    elif args.prompt:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            data = getpass.getpass("JSON: ")
        if len(data.encode("utf-8")) > limit:
            raise ArtifactSizeLimitError("intake:input_byte_limit")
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


_REQUIRED_GAP_PROMPTS: tuple[tuple[str, str], ...] = (
    ("personal_info.first_name", "First name"),
    ("personal_info.last_name", "Last name"),
    ("personal_info.location.country", "Country"),
)
_LOCAL_GAP_PROMPTS: tuple[tuple[str, str], ...] = (
    ("personal_info.email", "Email"),
    ("personal_info.phone_number", "Phone number"),
    ("personal_info.date_of_birth", "Date of birth (YYYY-MM-DD)"),
)


def _run_interactive_gaps(container: IntakeContainer, expected_revision: int | None) -> int:
    if not sys.stdin.isatty():
        print("intake: interactive_requires_tty", file=sys.stderr)
        return 1
    service = container.service
    state = service.get_active_state()
    if state is None:
        raise CandidateNotFoundError("candidate:not_found")
    candidate, review = state
    if expected_revision is not None and candidate.revision != expected_revision:
        raise StaleRevisionError("candidate:stale_revision")
    if review is None or not review.gaps:
        _show_state(state)
        return 0

    prompted_ids: set[str] = set()
    required_prompts: list[tuple[str, str]] = []
    for field_key, label in _REQUIRED_GAP_PROMPTS:
        matches = [g for g in review.gaps if g.reason == "required_fact_missing" and g.field_key == field_key]
        if matches:
            required_prompts.append((field_key, label))
            prompted_ids.update(g.gap_id for g in matches)

    local_prompts: list[tuple[str, str]] = []
    for field_key, label in _LOCAL_GAP_PROMPTS:
        matches = [g for g in review.gaps if g.reason == "local_fact_missing" and g.field_key == field_key]
        if matches:
            local_prompts.append((field_key, label))
            prompted_ids.update(g.gap_id for g in matches)

    remaining = [g for g in review.gaps if g.gap_id not in prompted_ids]

    dob_value: date | None = None
    review_fields: dict[str, str] = {}
    for field_key, label in (*required_prompts, *local_prompts):
        if field_key in _PRIVATE_REVIEW_FIELDS:
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                raw = getpass.getpass(f"{label} (Enter to skip): ").strip()
            if raw and field_key == "personal_info.date_of_birth":
                dob_value = date.fromisoformat(raw)
            elif raw:
                review_fields[field_key] = raw
        else:
            raw = input(f"{label} (Enter to skip): ").strip()
            if raw:
                review_fields[field_key] = raw

    if remaining:
        print("Remaining pending gaps:", file=sys.stderr)
        for idx, gap in enumerate(remaining, 1):
            print(f"  {idx}. {gap.field_key!r} ({gap.reason!r})", file=sys.stderr)

    if dob_value is not None:
        submitted = service.submit_upfront_facts(
            UpfrontPersonalFactsCommand(
                expected_revision=candidate.revision,
                personal_info=PersonalInfo(date_of_birth=dob_value),
            )
        )
        refreshed = service.get_active_state()
        if refreshed is None:
            raise CandidateNotFoundError("candidate:not_found")
        candidate = refreshed[0]
        if (candidate.candidate_id, candidate.revision) != (submitted.candidate_id, submitted.revision):
            raise StaleRevisionError("candidate:stale_revision")

    if review_fields:
        personal_kwargs: dict[str, object] = {}
        for key, attr in (
            ("personal_info.first_name", "first_name"),
            ("personal_info.last_name", "last_name"),
            ("personal_info.email", "email"),
            ("personal_info.phone_number", "phone_number"),
        ):
            if key in review_fields:
                personal_kwargs[attr] = review_fields[key]
        if "personal_info.location.country" in review_fields:
            personal_kwargs["location"] = Location(country=review_fields["personal_info.location.country"])
        service.apply_review_edits(
            ReviewPatchCommand(
                candidate_id=candidate.candidate_id,
                expected_revision=candidate.revision,
                personal_info=PersonalInfo.model_validate(personal_kwargs),
            )
        )

    _show_state(service.get_active_state())
    return 0


def _catalog_json(catalog: SkillCatalog) -> dict[str, object]:
    return {
        "skills": [skill.model_dump(mode="json") for skill in catalog.skills],
        "relations": [relation.model_dump(mode="json") for relation in catalog.relations],
        "enrichment_note": (
            "llm_validated relations (for example FastAPI implies Backend Web APIs) are added by enrich-skills"
        ),
    }


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.action == "gaps" and not sys.stdin.isatty():
        print("intake: interactive_requires_tty", file=sys.stderr)
        return 1
    try:
        settings = AppSettings()
        container: IntakeContainer = build_intake_container(settings)
        service = container.service
        if args.action == "catalog-list":
            print(json.dumps(_catalog_json(container.skill_service.catalog())))
            return 0
        if args.action == "resolve-skill":
            state = service.get_active_state()
            if state is None:
                raise CandidateNotFoundError("candidate:not_found")
            reference_date: date = args.reference_date or date.today()
            results = container.skill_service.resolve(
                state[0], args.skill_names, reference_date=reference_date,
            )
            print(
                json.dumps(
                    {
                        "candidate_id": state[0].candidate_id,
                        "reference_date": reference_date.isoformat(),
                        "results": [result.model_dump(mode="json") for result in results],
                    }
                )
            )
            return 0
        if args.action == "enrich-skills":
            asyncio.run(container.skill_service.enrich(args.skill_names))
            print(json.dumps(_catalog_json(container.skill_service.catalog())))
            return 0
        if args.action == "upfront":
            service.submit_upfront_facts(_read_command(args, UpfrontPersonalFactsCommand, settings.max_resume_bytes))
        elif args.action == "review":
            service.apply_review_edits(_read_command(args, ReviewPatchCommand, settings.max_resume_bytes))
        elif args.action == "ingest":
            path: Path = args.resume_file
            raw_bytes = _read_file(path, settings.max_resume_bytes, private=False)
            asyncio.run(
                service.ingest_and_extract_resume(
                    raw_bytes=raw_bytes, filename=path.name, expected_revision=args.expected_revision,
                ),
            )
        elif args.action == "confirm":
            state = service.get_active_state()
            if state is None:
                raise CandidateNotFoundError("candidate:not_found")
            service.confirm_candidate_ready(
                ConfirmReadyCommand(candidate_id=state[0].candidate_id, expected_revision=args.expected_revision),
            )
        elif args.action == "gaps":
            return _run_interactive_gaps(container, args.expected_revision)
        _show_state(service.get_active_state())
    except DomainError as error:
        print(f"intake: {type(error).__name__}", file=sys.stderr)
        return 1
    except (EOFError, getpass.GetPassWarning, OSError, ValidationError, ValueError):
        print("intake: invalid_input", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
