"""Single-file terminal app and direct CLI handler for Job Automation.

Run ``python -m job_automation`` with no arguments to open the interactive terminal app,
or use direct one-step commands:
  - ``python -m job_automation web``  (a local page in your browser; no terminal skills needed)
  - ``python -m job_automation load /path/to/resume.pdf``
  - ``python -m job_automation auto [--watch MINUTES]``
  - ``python -m job_automation run --title "Junior AI Developer" --location CA [--no-form]``
  - ``python -m job_automation traces [N]``
  - ``python -m job_automation reset [--yes]``
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import re
import shlex
import shutil
import sys
import threading
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NoReturn

import pycountry

from job_automation.candidate.domain.intake import ROLE_EVIDENCE_REVIEW_CODE, UpfrontPersonalFactsCommand
from job_automation.candidate.domain.models import Candidate, Location, PersonalInfo, WorkAuthorization
from job_automation.candidate.domain.work_auth import confirmed_authorizations
from job_automation.entrypoints import _auto, _intake, _job_search
from job_automation.entrypoints.bootstrap import (
    RunCounters,
    build_intake_container,
    build_pipeline_ports,
)
from job_automation.entrypoints.config import AppSettings, PreflightError, require_form_model
from job_automation.entrypoints.run_diary import Did, build_run_diary, did_for_load, expected_outcome
from job_automation.infrastructure.storage.candidate_repo import SQLiteCandidateRepository
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase, private_directory
from job_automation.infrastructure.tracing.trace_sink import read_recent_traces
from job_automation.jobs.domain.search_plan import build_search_plan
from job_automation.jobs.domain.sites import FormSiteConfigError, parse_form_sites
from job_automation.jobs.ports import PROFILE_TITLE
from job_automation.shared.errors import (
    CandidateNotReadyError,
    DomainError,
    OwnerNameRequiredError,
    SendReviewRequiredError,
)
from job_automation.shared.llm import LLMError, LLMPort

_STATE_FILE = "app_state.json"
_ERROR_CODE = re.compile(r"[a-z_]+(:[a-z_]+)*")
_INTAKE_ACTIONS = frozenset(
    {"upfront", "profile", "review", "ingest", "confirm", "gaps", "status",
    "resolve-skill", "catalog-list", "enrich-skills"}
)


def _load_state(settings: AppSettings) -> dict[str, Any]:
    path = settings.app_data_root / _STATE_FILE
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save_state(settings: AppSettings, updates: dict[str, Any]) -> None:
    state = _load_state(settings)
    state.update(updates)
    private_directory(settings.app_data_root)
    path = settings.app_data_root / _STATE_FILE
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(state, ensure_ascii=False, indent=2) + "\n")


def _clean_path(raw: str) -> Path:
    """Handle drag-and-drop terminal paths with quotes or backslash-escaped spaces."""
    text = raw.strip()
    if not text:
        return Path("")
    try:
        parts = shlex.split(text)
        if len(parts) == 1:
            text = parts[0]
    except ValueError:
        text = text.strip("'\"")
    return Path(text).expanduser()


def _active_candidate(settings: AppSettings) -> Candidate | None:
    db_path = settings.app_data_root / "application.db"
    if not db_path.is_file():
        return None
    db = SQLiteDatabase(db_path)
    db.apply_migrations()
    found = SQLiteCandidateRepository(db).get_active_candidate()
    return None if found is None else found[0]


def format_profile_summary(candidate: Candidate | None) -> str:
    """Concise human-readable profile view."""
    if candidate is None:
        return "No profile loaded yet."
    info = candidate.personal_info
    name = " ".join(part for part in (info.first_name, info.middle_name, info.last_name) if part) or "(no name)"
    loc_parts = []
    if info.location:
        loc_parts = [p for p in (info.location.city, info.location.region, info.location.country) if p]
    location = ", ".join(loc_parts) if loc_parts else "(not set)"
    auths = ", ".join(
        f"{a.country_code}:{'yes' if a.authorized else 'no'}"
        + ("" if a.requires_sponsorship is None else ("/spon" if a.requires_sponsorship else "/no-spon"))
        + (" (suggested from your résumé, not confirmed)" if a.source == "resume_default" else "")
        for a in candidate.application_profile.work_authorizations
    ) or "(not set)"
    roles = sum(len(emp.positions) for emp in candidate.employment)
    top_skills = ", ".join(s.name for s in candidate.skills[:10])
    extra_skills = f" (+{len(candidate.skills) - 10} more)" if len(candidate.skills) > 10 else ""
    lines = [
        f"  Name:       {name}",
        f"  Contact:    {info.email or '(no email)'} | {info.phone_number or '(no phone)'}",
        f"  Location:   {location}",
        f"  Work auth:  {auths}",
        f"  Experience: {roles} role(s), {len(candidate.projects)} project(s), {len(candidate.education)} education",
        f"  Skills ({len(candidate.skills)}): {top_skills}{extra_skills}",
    ]
    where = info.location
    missing = [
        label for label, value in (
            ("first name", info.first_name), ("last name", info.last_name),
            ("street address", where and where.street), ("postal code", where and where.postal_code),
            ("profile link", candidate.links), ("phone", info.phone_number), ("email", info.email),
        ) if not value
    ]  # fmt: skip
    if missing:
        lines.append(f"  Missing:    {', '.join(missing)} (add with the `review` command)")
    return "\n".join(lines)


def load_resume(
    settings: AppSettings,
    resume_path: Path,
    *,
    llm_port: LLMPort | None = None,
    owner_name: str | None = None,
    ask: Callable[[str], str] | None = None,
    private_lines: Sequence[str] | None = None,
    released_lines: Sequence[str] = (),
) -> Candidate:
    """Decode and save a résumé. The owner checks what will be sent (with ``ask``, or by passing
    ``private_lines``) before the first model call. An incomplete role recovery is saved for review, not for a run.

    Every load that gets past reading the file appends one run diary entry (saved, review stop or error); the
    outcome and any exception are passed on unchanged.
    """
    raw = _intake.read_file(resume_path, settings.max_resume_bytes, private=False)
    diary, counters = build_run_diary(settings), RunCounters()
    try:
        container = build_intake_container(settings, llm_port=llm_port, counters=counters)
        current = container.service.get_active_state()
        expected = current[0].revision if current is not None else None
        candidate, review = _intake.with_owner_name(
            lambda name: _intake.with_send_review(
                lambda private, released: asyncio.run(
                    container.service.ingest_and_extract_resume(
                        raw_bytes=raw, filename=resume_path.name, expected_revision=expected, owner_name=name,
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
        if review.role_evidence_requires_review:
            raise CandidateNotReadyError(ROLE_EVIDENCE_REVIEW_CODE)
    except SendReviewRequiredError:
        raise  # nothing was sent yet: the caller shows the lines and loads again
    except Exception as exc:
        if diary is not None:
            diary.record_load(did_for_load(settings.llm_provider), exc, model_calls=counters())
        raise
    if diary is not None:
        diary.record_load(did_for_load(settings.llm_provider), None, model_calls=counters())
    return candidate


def _start_title(candidate: Candidate) -> str:
    """The profile's search plan; any title when the résumé names nothing to search for."""
    plan = build_search_plan(
        [role.title for employer in candidate.employment for role in employer.positions],
        [skill.name for skill in candidate.skills],
        None,
    )
    return PROFILE_TITLE if plan.families or plan.own_titles else "*"


def _start_location(candidate: Candidate) -> str:
    location = candidate.personal_info.location
    if location and location.country:
        try:
            return str(pycountry.countries.lookup(location.country.strip()).alpha_2)
        except LookupError:
            pass
    return "CA"  # Search scope only. Never a claim of work authorization.


def _start_pdf(settings: AppSettings, path: Path, owner_name: str | None = None) -> int:
    """Load one PDF and pass its search to the normal bounded run, never to a submission command."""
    try:
        settings = settings.for_public_start()
    except ValueError as exc:
        print(_load_error_code(exc), file=sys.stderr)
        return 2
    try:
        if path.suffix.lower() != ".pdf" or not path.is_file():
            print("start:pdf_required", file=sys.stderr)
            return 2
        candidate = load_resume(settings, path, owner_name=owner_name, ask=_terminal_ask())
    except (DomainError, LLMError, OSError, ValueError) as exc:
        _report_load_error(exc)
        return 1
    settings.pin_candidate(candidate.candidate_id, candidate.revision)
    title = settings.run_title.strip() or _start_title(candidate)
    location = settings.run_location.strip() or _start_location(candidate)
    country = location.rsplit(",", 1)[-1].strip().upper()
    facts = confirmed_authorizations(candidate.application_profile)
    fact = next((f for f in facts if f.country_code == country), None)
    today = datetime.now(UTC).date().isoformat()
    if fact and (not fact.authorized or (fact.valid_until and fact.valid_until < today[:len(fact.valid_until)])):
        print("start:work_authorization_denied_or_expired", file=sys.stderr)
        return 1
    if fact is not None and fact.requires_sponsorship is not None:  # the profile is confirmed: run to the end
        print("Filling a Greenhouse form may send fields and files to the employer. Only you can click Submit.")
        return _run_auto(
            settings.without_public_start(), title=title, location=location,
            greenhouse_board=settings.greenhouse_boards,
        )
    run = [
        "run", f"--title={title}", f"--location={location}", "--form-site=greenhouse", "--no-submit",
    ]
    if settings.greenhouse_boards is not None:  # unset = the whole board catalog
        run.insert(3, f"--greenhouse-board={settings.greenhouse_boards}")
    run.append("--no-form")
    print("Provisional drafts only: work authorization or sponsorship is unconfirmed. No forms will open.")
    print("To apply, run: python -m job_automation auto (it asks you those two questions first).")
    return _job_search.run(build_parser().parse_args(run), start_settings=settings)


def _run_auto(settings: AppSettings, **options: Any) -> int:
    """`run_auto` with the terminal's prompts; Ctrl-C stops it."""
    try:
        return _auto.run_auto(
            settings, _auto.TerminalPrompts(settings.mail_user), _auto.print_event, threading.Event(), **options
        )
    except KeyboardInterrupt:
        print("\nStopped.")
        return 130


def _terminal_ask() -> Callable[[str], str] | None:
    return _ask if sys.stdin.isatty() else None


def _report_load_error(exc: Exception) -> None:
    print(_load_error_code(exc), file=sys.stderr)
    if isinstance(exc, OwnerNameRequiredError):
        print('Nothing was sent to a model. Pass --name "Your Full Name" as written in the résumé.', file=sys.stderr)
    elif isinstance(exc, SendReviewRequiredError):
        print(_intake.SEND_REVIEW_HELP, file=sys.stderr)


def _load_error_code(exc: Exception) -> str:
    """The typed code carried by the exception, or its type name when the message is not a bare code."""
    message = str(exc)
    return message if _ERROR_CODE.fullmatch(message) else type(exc).__name__


def archive_database(settings: AppSettings) -> Path | None:
    """Move ``application.db`` (and WAL/SHM sidecars) to a timestamped backup for a clean start."""
    db_path = settings.app_data_root / "application.db"
    if not db_path.exists():
        return None
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    backup = settings.app_data_root / f"application.db.bak-{stamp}"
    shutil.move(str(db_path), str(backup))
    for suffix in ("-wal", "-shm"):
        sidecar = settings.app_data_root / f"application.db{suffix}"
        if sidecar.exists():
            shutil.move(str(sidecar), str(settings.app_data_root / f"{backup.name}{suffix}"))
    return backup


def print_traces(settings: AppSettings, *, limit: int = 20) -> int:
    rows = read_recent_traces(settings.app_data_root, limit=limit)
    if not rows:
        print(f"No traces yet in {settings.app_data_root / 'traces'}")
        return 0
    print(f"{'time (UTC)':<20} {'workflow':<14} {'event':<16} {'model':<16} {'tokens':<11} {'ms':>7}  detail")
    for row in rows:
        ts = str(row.get("ts", ""))[:19].replace("T", " ")
        workflow = str(row.get("workflow") or "-")[:14]
        event = str(row.get("event") or "-")[:16]
        model = str(row.get("model") or "-")[:16]
        pt = row.get("prompt_tokens")
        ct = row.get("completion_tokens")
        tokens = f"{pt}/{ct}" if pt is not None or ct is not None else "-"
        ms = f"{row['elapsed_ms']:.0f}" if isinstance(row.get("elapsed_ms"), (int, float)) else "-"
        detail = str(row.get("error") or row.get("prompt_version") or row.get("prompt_id") or row.get("node") or "")
        meta = row.get("trace_meta")
        if isinstance(meta, dict):
            pairs = " ".join(f"{k}={v}" for k, v in meta.items() if type(v) is int)
            detail = f"{detail} {pairs}".strip()
        print(f"{ts:<20} {workflow:<14} {event:<16} {model:<16} {tokens:<11} {ms:>7}  {detail}")
    return 0


def _ask(prompt: str, reader: Callable[[str], str] = input) -> str:
    try:
        return reader(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        return ""


def _edit_profile_interactive(settings: AppSettings, reader: Callable[[str], str] = input) -> None:
    container = build_intake_container(settings)
    state = container.service.get_active_state()
    candidate = state[0] if state is not None else None
    info = candidate.personal_info if candidate is not None else PersonalInfo()
    loc = info.location or Location()
    print("\n--- Quick Edit Profile (Enter keeps current value) ---")
    first = _ask(f"First name [{info.first_name or ''}]: ", reader) or info.first_name
    last = _ask(f"Last name [{info.last_name or ''}]: ", reader) or info.last_name
    email = _ask(f"Email [{info.email or ''}]: ", reader) or info.email
    phone = _ask(f"Phone [{info.phone_number or ''}]: ", reader) or info.phone_number
    city = _ask(f"City [{loc.city or ''}]: ", reader) or loc.city
    country_raw = _ask(f"Country [{loc.country or ''}]: ", reader)
    country = loc.country
    if country_raw:
        try:
            country = str(pycountry.countries.lookup(country_raw).name)
        except LookupError:
            print(f"Unknown country '{country_raw}', keeping {loc.country or '(none)'}.")
    auths = list(candidate.application_profile.work_authorizations) if candidate else []
    auth_raw = _ask("Add/update work authorization country code (e.g. CA, US, Enter to skip): ", reader)
    if auth_raw:
        try:
            code = str(pycountry.countries.lookup(auth_raw).alpha_2)
            ok = _ask(f"Authorized to work in {code}? [Y/n]: ", reader).lower() not in ("n", "no")
            spon_raw = _ask(f"Need sponsorship in {code}? [y/N]: ", reader).lower()
            spon = spon_raw in ("y", "yes")
            by_code = {a.country_code: a for a in auths}
            by_code[code] = WorkAuthorization(
                country_code=code,
                authorized=ok,
                requires_sponsorship=spon,
                confirmed_at=datetime.now(UTC),
            )
            auths = list(by_code.values())
        except LookupError:
            print(f"Unknown country '{auth_raw}', skipped work authorization.")

    personal_data: dict[str, Any] = {
        "first_name": first,
        "last_name": last,
        "email": email,
        "phone_number": phone,
    }
    if city or country:
        personal_data["location"] = loc.model_copy(update={"city": city, "country": country})
    cmd_data: dict[str, Any] = {
        "expected_revision": candidate.revision if candidate is not None else None,
        "personal_info": PersonalInfo.model_validate(personal_data),
    }
    if auths:
        base = candidate.application_profile.model_dump() if candidate is not None else {}
        cmd_data["application_profile"] = {**base, "work_authorizations": auths}
    saved = container.service.submit_upfront_facts(UpfrontPersonalFactsCommand.model_validate(cmd_data))
    print("\nSaved! Profile is ready to use:")
    print(format_profile_summary(saved))


def _unfinished_run(settings: AppSettings) -> str | None:
    """The latest run with a stored checkpoint (S18); fail-closed if the run-state file is unavailable."""
    return _job_search._unfinished_run(settings)


def _run_pipeline_interactive(settings: AppSettings, reader: Callable[[str], str] = input) -> None:
    if _active_candidate(settings) is None:
        print("\nLoad a résumé first (option 1).")
        return
    saved = _load_state(settings)
    default_title = str(saved.get("last_title") or settings.run_title or "")
    default_loc = str(saved.get("last_location") or settings.run_location or "CA")
    print("\n--- Run Job Pipeline ---")
    unfinished = _unfinished_run(settings)
    resuming = unfinished is not None and _ask(
        f"Unfinished run {unfinished} found. Resume it? [y/N]: ", reader
    ).lower() in ("y", "yes")
    if resuming:
        title, location = default_title, default_loc
    else:
        title = _ask(f"Job title [{default_title or 'from your profile'}]: ", reader) or default_title
        location = _ask(f"Location (CC for remote, or 'City, Region, CC') [{default_loc}]: ", reader) or default_loc
    mode = _ask("Open browser form after tailoring? [y/N]: ", reader).lower()
    use_form = mode in ("y", "yes")
    try:
        require_form_model(settings, forms_enabled=use_form)  # D5: fail before search and tailoring
    except PreflightError as exc:
        print(exc.code)
        return
    try:  # S35 D3: the menu path honours RUN_FORM_SITES too, validated before any search
        form_sites = parse_form_sites(settings.run_form_sites)
    except FormSiteConfigError as exc:
        print(exc.code)
        return
    _save_state(settings, {"last_title": title, "last_location": location})

    verb = "Resuming" if resuming else "Running"
    print(f"\n{verb}: '{title or 'your profile titles'}' in '{location}' (form={'on' if use_form else 'off'})...")
    pipeline = build_pipeline_ports(
        settings, title=title, location=location, run_id=unfinished if resuming else None,
        form_sites=form_sites,
    )
    session = None
    if use_form:
        pipeline, session = _job_search.attach_form_stage(
            settings, pipeline, pronouns=_job_search._terminal_pronouns,
        )
    report = asyncio.run(
        _job_search._drive(
            pipeline,
            session,
            max_requests=settings.search_max_requests,
            backoff=settings.search_backoff_seconds,
            resume=resuming,
            run_id=unfinished if resuming else None,
            diary=build_run_diary(settings),
            did=Did(
                "run",
                tuple(flag for flag, on in (("--no-form", not use_form), ("--resume", resuming)) if on),
                expected_outcome("run", no_form=not use_form, resume=resuming),
            ),
        )
    )
    out_dir = settings.app_data_root / "output" / report.run_id
    print(f"\nRun {report.run_id} finished: stopped={report.stopped}, last_step={report.last_step}")
    if report.error:
        print(f"Error: {report.error}")
    print(f"Postings inspected: {len(report.postings)}")
    if report.documents:
        print(f"Documents written:  {', '.join(report.documents)}")
    print(f"Output folder:      {out_dir}")
    if report.next_step:
        print(f"Next:               {report.next_step}")



def _settings_interactive(settings: AppSettings, reader: Callable[[str], str] = input) -> None:
    print("\n--- Settings & Maintenance ---")
    print(f"  Data root:       {settings.app_data_root}")
    print(f"  Provider:        {settings.llm_provider}")
    print(f"  Models:          extract={settings.effective_model_name('MODEL_EXTRACT') or '(unset)'} "
          f"| writer={settings.effective_model_name('MODEL_WRITER') or '(unset)'} "
          f"| form={settings.effective_model_name('MODEL_FORM') or '(unset)'}")
    print("  Document review: always")
    print("  Submission:      manual only")
    print(f"  LLM tracing:     {'on' if settings.trace_enabled else 'off'} ({settings.app_data_root / 'traces'})")
    print("\n  [r] Archive & reset DB   [Enter] Back")
    choice = _ask("Choice: ", reader).lower()
    if choice == "r":
        confirm = _ask("Archive current DB and start fresh? [y/N]: ", reader).lower()
        if confirm in ("y", "yes"):
            backup = archive_database(settings)
            if backup is not None:
                print(f"Archived database to: {backup}")
            else:
                print("No database file found — already clean.")


def run_terminal_app(
    settings: AppSettings | None = None,
    *,
    reader: Callable[[str], str] = input,
) -> int:
    """Interactive terminal menu — everything in one place, no multi-command ceremony."""
    cfg = settings or AppSettings()
    while True:
        candidate = _active_candidate(cfg)
        name = "(none)"
        if candidate is not None:
            info = candidate.personal_info
            name = " ".join(p for p in (info.first_name, info.last_name) if p) or candidate.candidate_id
            name = f"{name} ({len(candidate.skills)} skills)"
        print("\n==========================================")
        print("  Job Automation")
        print("==========================================")
        print(f"  Profile:  {name}")
        print(f"  Provider: {cfg.llm_provider} ({cfg.effective_model_name('MODEL_EXTRACT') or '(unset)'}) "
              f"| Trace: {'on' if cfg.trace_enabled else 'off'}")
        print("------------------------------------------")
        print("  Drop a résumé PDF here to start. Live form filling may share data before you click Submit.")
        print("  1. Load / replace résumé")
        print("  2. View / edit profile")
        print("  3. Run job search & tailoring")
        print("  4. View recent LLM traces")
        print("  5. Settings & reset DB")
        print("  q. Quit")
        try:
            raw_choice = reader("\nDrop a PDF or select [1-5, q]: ").strip()
            choice = raw_choice.lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if choice in ("q", "quit", "exit"):
            return 0
        try:
            if choice == "1":
                raw_path = _ask("Path to résumé (PDF/DOCX/TXT/MD, drag & drop supported): ", reader)
                if not raw_path:
                    continue
                path = _clean_path(raw_path)
                if not path.is_file():
                    print(f"File not found: {path}")
                    continue
                print(f"Extracting {path.name}...")
                loaded = load_resume(cfg, path, ask=_ask)
                print("\nLoaded and ready to use:")
                print(format_profile_summary(loaded))
                if _ask("\nEdit contact or work authorization now? [y/N]: ", reader).lower() in ("y", "yes"):
                    _edit_profile_interactive(cfg, reader)
            elif choice == "2":
                print("\n--- Current Profile ---")
                print(format_profile_summary(candidate))
                if _ask("\nEdit profile? [y/N]: ", reader).lower() in ("y", "yes"):
                    _edit_profile_interactive(cfg, reader)
            elif choice == "3":
                _run_pipeline_interactive(cfg, reader)
            elif choice == "4":
                print()
                print_traces(cfg, limit=25)
            elif choice == "5":
                _settings_interactive(cfg, reader)
            elif _clean_path(raw_choice).suffix.lower() == ".pdf":
                _start_pdf(cfg, _clean_path(raw_choice))
            else:
                print("Choose 1-5 or q.")
        except (DomainError, OSError, ValueError) as exc:
            print(f"Error: {type(exc).__name__}: {exc}", file=sys.stderr)


class _PrivateInputParser(argparse.ArgumentParser):
    """Reports argument errors by code only: argparse would echo rejected (possibly private) values.

    The code is prefixed with the failing command (``bench: invalid_arguments``); a subparser takes its own name
    unless a label is given.
    """

    def __init__(self, *args: Any, label: str | None = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._label = label or self.prog.rsplit(" ", maxsplit=1)[-1]

    def parse_args(self, args: Sequence[str] | None = None, namespace: Any = None) -> Any:
        """Unknown trailing arguments are reported by this parser, so it borrows the chosen command's label."""
        for action in self._actions:
            if isinstance(action, argparse._SubParsersAction):
                chosen = action.choices.get(next(iter(args or ()), ""))
                self._label = getattr(chosen, "_label", self._label)
        return super().parse_args(args, namespace)

    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        self.exit(2, f"{self._label}: invalid_arguments\n")


def _settings_with_provider(provider: str | None) -> AppSettings:
    settings = AppSettings()
    if provider is not None:
        return settings.model_copy(update={"llm_provider": provider})
    return settings


def _add_provider_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--provider",
        choices=("ollama", "nvidia", "groq"),
        default=None,
        help="LLM provider for résumé processing and pipeline calls (default: LLM_PROVIDER or nvidia).",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = _PrivateInputParser(
        prog="python -m job_automation",
        description="Job Automation: run with no arguments for the interactive terminal app.",
        allow_abbrev=False,
    )
    actions = parser.add_subparsers(dest="action", required=True)
    app_cmd = actions.add_parser("app", allow_abbrev=False, help="Open the interactive terminal app (the default).")
    _add_provider_flag(app_cmd)
    web_cmd = actions.add_parser("web", allow_abbrev=False, help="Use WorkCopilot from a page in your browser.")
    web_cmd.add_argument("--port", type=int, default=0, help="Local port (default: any free one).")
    web_cmd.add_argument("--no-browser", action="store_true", help="Print the link instead of opening it.")
    load = actions.add_parser("load", allow_abbrev=False, help="Load a résumé file and show the profile summary.")
    load.add_argument("resume_file")
    load.add_argument("--name", help=_intake.OWNER_NAME_HELP)
    _add_provider_flag(load)
    start = actions.add_parser(
        "start", allow_abbrev=False,
        help="Load a PDF and prepare one Greenhouse application. Filling may share data before manual Submit.",
    )
    start.add_argument("resume_file")
    start.add_argument("--name", help=_intake.OWNER_NAME_HELP)
    _add_provider_flag(start)

    auto = actions.add_parser(
        "auto", allow_abbrev=False,
        help="Search, prepare and fill until nothing is left; stops for your approval, answers and Submit.",
    )
    auto.add_argument("--title", default="", help="One title phrase; omit to search the titles of your profile.")
    auto.add_argument("--location", default="", help="CC or 'City, Region, CC'; omit to use your profile.")
    auto.add_argument("--greenhouse-board", default=None, help="Debug: 1–5 board slugs instead of the catalog.")
    auto.add_argument("--watch", type=float, default=None, metavar="MINUTES", help="Keep searching at this interval.")
    _add_provider_flag(auto)

    traces = actions.add_parser("traces", allow_abbrev=False, help="Show the most recent model-call traces.")
    traces.add_argument("limit", nargs="?", default="")
    reset = actions.add_parser("reset", allow_abbrev=False, help="Archive the database and start fresh.")
    reset.add_argument("--yes", action="store_true", help="Do not ask for confirmation.")
    _intake.add_commands(actions)
    _job_search.add_commands(actions)
    run_cmd = actions.choices.get("run")
    if run_cmd is not None:
        _add_provider_flag(run_cmd)
    return parser


def main(argv: Sequence[str] | None = None, *, ports: _job_search.CliPorts | None = None) -> int:
    """The single entry point: no arguments opens the terminal app; subcommands run directly."""
    # Plain input() holds the C stdin lock, so a review left waiting after Ctrl-C would block the exit.
    with contextlib.suppress(ImportError):  # readline reads without that lock; Windows has no readline
        import readline  # noqa: F401, PLC0415
    raw = list(sys.argv[1:] if argv is None else argv)
    if not raw:
        return run_terminal_app()
    args = build_parser().parse_args(raw)
    action: str = args.action
    provider: str | None = getattr(args, "provider", None)
    if action == "web":
        from job_automation.entrypoints import web  # noqa: PLC0415 - web imports this module

        return web.serve(args.port, open_browser=not args.no_browser)
    if action == "app":
        return run_terminal_app(_settings_with_provider(provider))

    if action == "start":
        if ports is not None:
            print("start:offline_unsupported", file=sys.stderr)
            return 2
        try:
            return _start_pdf(_settings_with_provider(provider), _clean_path(args.resume_file), args.name)
        except (OSError, RuntimeError, ValueError):
            print("start:invalid_input", file=sys.stderr)
            return 2
    if action == "auto":
        if ports is not None or (args.watch is not None and args.watch <= 0):
            print("auto: invalid_arguments", file=sys.stderr)
            return 2
        return _run_auto(
            _settings_with_provider(provider), title=args.title, location=args.location,
            greenhouse_board=args.greenhouse_board, watch_minutes=args.watch,
        )
    if action == "load":
        settings = _settings_with_provider(provider)
        if settings.llm_provider != "ollama":
            try:  # a missing cloud key or model is a config error, not an unavailable model
                settings.for_public_start()
            except ValueError as exc:
                print(_load_error_code(exc), file=sys.stderr)
                return 2
        path = _clean_path(args.resume_file)
        if not path.is_file():
            print(f"File not found: {path}", file=sys.stderr)
            return 1
        try:
            candidate = load_resume(settings, path, owner_name=args.name, ask=_terminal_ask())
        except (DomainError, LLMError) as exc:
            _report_load_error(exc)
            return 1
        confirmed = candidate.intake_status == "ready"
        print("Loaded and ready:" if confirmed else "Loaded. Check it with `profile`, then run `confirm`:")
        print(format_profile_summary(candidate))
        return 0
    if action == "traces":
        return print_traces(AppSettings(), limit=int(args.limit) if args.limit.isdigit() else 25)
    if action == "reset":
        settings = AppSettings()
        if not args.yes:
            ans = _ask(f"Archive {settings.app_data_root / 'application.db'} and start fresh? [y/N]: ")
            if ans.lower() not in ("y", "yes"):
                print("Cancelled.")
                return 0
        backup = archive_database(settings)
        print(f"Archived database to: {backup}" if backup else "No database file found — already clean.")
        return 0
    if action in _INTAKE_ACTIONS:
        return _intake.run(args)
    if action == "run" and ports is None:  # run and `run --resume`: fail before search/graph/model (D5)
        settings = _settings_with_provider(provider)
        try:
            require_form_model(settings, forms_enabled=not args.no_form)
        except PreflightError as exc:
            print(exc.code, file=sys.stderr)
            return 2
        return _job_search.run(args, ports=ports, start_settings=settings if provider is not None else None)
    return _job_search.run(args, ports=ports)
