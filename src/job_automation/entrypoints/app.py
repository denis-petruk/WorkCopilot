"""Single-file terminal app and direct CLI handler for Job Automation.

Run ``python -m job_automation`` with no arguments to open the interactive terminal app,
or use direct one-step commands:
  - ``python -m job_automation load /path/to/resume.pdf``
  - ``python -m job_automation run --title "Junior AI Developer" --location CA [--no-form]``
  - ``python -m job_automation traces [N]``
  - ``python -m job_automation bench [all|<stage>] [--live] [--update-docs]``
  - ``python -m job_automation reset [--yes]``
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shlex
import shutil
import sys
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any, NoReturn

import pycountry

from job_automation.benchmarks import runner as bench
from job_automation.candidate.domain.intake import UpfrontPersonalFactsCommand
from job_automation.candidate.domain.models import Candidate, Location, PersonalInfo, WorkAuthorization
from job_automation.entrypoints import _intake, _job_search
from job_automation.entrypoints.bootstrap import (
    build_forms_container,
    build_intake_container,
    build_pipeline_ports,
    build_run_form_stage,
    build_tailoring_container,
)
from job_automation.entrypoints.config import AppSettings, PreflightError, preflight_live_bench, require_form_model
from job_automation.infrastructure.storage.candidate_repo import SQLiteCandidateRepository
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase, private_directory
from job_automation.infrastructure.tracing.trace_sink import read_recent_traces
from job_automation.jobs.domain.sites import FormSiteConfigError, parse_form_sites
from job_automation.shared.errors import DomainError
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
    return "\n".join(lines)


def load_resume(
    settings: AppSettings,
    resume_path: Path,
    *,
    llm_port: LLMPort | None = None,
) -> Candidate:
    """Single-step résumé load: decodes, extracts, saves, and is immediately ready for ``run``."""
    raw = _intake.read_file(resume_path, settings.max_resume_bytes, private=False)
    container = build_intake_container(settings, llm_port=llm_port)
    current = container.service.get_active_state()
    expected = current[0].revision if current is not None else None
    candidate, _review = asyncio.run(
        container.service.ingest_and_extract_resume(
            raw_bytes=raw,
            filename=resume_path.name,
            expected_revision=expected,
        )
    )
    return candidate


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
    default_title = str(saved.get("last_title") or settings.run_title or "Junior AI Developer")
    default_loc = str(saved.get("last_location") or settings.run_location or "CA")
    print("\n--- Run Job Pipeline ---")
    unfinished = _unfinished_run(settings)
    resuming = unfinished is not None and _ask(
        f"Unfinished run {unfinished} found. Resume it? [y/N]: ", reader
    ).lower() in ("y", "yes")
    if resuming:
        title, location = default_title, default_loc
    else:
        title = _ask(f"Job title [{default_title}]: ", reader) or default_title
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
    print(f"\n{verb}: '{title}' in '{location}' (form={'on' if use_form else 'off'})...")
    pipeline = build_pipeline_ports(
        settings, title=title, location=location, run_id=unfinished if resuming else None,
        form_sites=form_sites,
    )
    session = None
    if use_form:
        pause = partial(_job_search._terminal_pause, user=settings.mail_user)
        with _job_search._run_counters(pipeline):
            forms, documents = build_run_form_stage(
                settings, pause=pause, review=_job_search._terminal_final_review,
                pronouns=_job_search._terminal_pronouns,
            )
        pipeline = replace(
            pipeline,
            form=_job_search._pipeline_form(settings, pipeline, forms=forms, documents=documents),
        )
        pipeline, session = _job_search._with_interrupts(settings, pipeline, forms=forms, documents=documents)
    report = asyncio.run(
        _job_search._drive(
            pipeline,
            session,
            max_requests=settings.jobspy_max_requests,
            backoff=settings.jobspy_backoff_seconds,
            resume=resuming,
            run_id=unfinished if resuming else None,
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


def _benchmarks_interactive(reader: Callable[[str], str] = input) -> None:
    stages = ", ".join(bench.STAGES)
    print(f"\n--- Benchmarks ---\nAvailable stages: all, {stages}")
    stage = _ask("Stage [all]: ", reader) or "all"
    live = _ask("Use live local Ollama? [y/N]: ", reader).lower() in ("y", "yes")
    argv = ["bench", stage, "--update-docs"]
    if live:
        argv.append("--live")
    main(argv)


def _settings_interactive(settings: AppSettings, reader: Callable[[str], str] = input) -> None:
    db = SQLiteDatabase(settings.app_data_root / "application.db")
    db.apply_migrations()
    pause = partial(_job_search._terminal_pause, user=settings.mail_user)
    forms = build_forms_container(settings, db, pause=pause, review=_job_search._terminal_final_review)
    docs = build_tailoring_container(settings, db)
    print("\n--- Settings & Maintenance ---")
    print(f"  Data root:       {settings.app_data_root}")
    print(f"  Models:          extract={settings.model_extract} | writer={settings.model_writer or '(unset)'} "
          f"| form={settings.model_form or '(unset)'}")
    print(f"  Document review: {'on' if docs.repo.document_review() else 'off'}")
    print(f"  Final review:    {'on' if forms.gate.reviewing() else 'off'}")
    print(f"  LLM tracing:     {'on' if settings.trace_enabled else 'off'} ({settings.app_data_root / 'traces'})")
    print("\n  [d] Toggle document review   [f] Toggle final review   [r] Archive & reset DB   [Enter] Back")
    choice = _ask("Choice: ", reader).lower()
    if choice == "d":
        new_val = not docs.repo.document_review()
        docs.repo.set_document_review(new_val)
        print(f"Document review is now {'on' if new_val else 'off'}.")
    elif choice == "f":
        new_val = not forms.gate.reviewing()
        print(forms.gate.set_review(new_val))
    elif choice == "r":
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
        print(f"  Profile: {name}")
        print(f"  Model:   {cfg.model_extract} | Trace: {'on' if cfg.trace_enabled else 'off'}")
        print("------------------------------------------")
        print("  1. Load / replace résumé")
        print("  2. View / edit profile")
        print("  3. Run job search & tailoring")
        print("  4. Run benchmarks (updates docs)")
        print("  5. View recent LLM traces")
        print("  6. Settings & reset DB")
        print("  q. Quit")
        try:
            choice = reader("\nSelect [1-6, q]: ").strip().lower()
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
                loaded = load_resume(cfg, path)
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
                _benchmarks_interactive(reader)
            elif choice == "5":
                print()
                print_traces(cfg, limit=25)
            elif choice == "6":
                _settings_interactive(cfg, reader)
            else:
                print("Choose 1-6 or q.")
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


def build_parser() -> argparse.ArgumentParser:
    parser = _PrivateInputParser(
        prog="python -m job_automation",
        description="Job Automation: run with no arguments for the interactive terminal app.",
        allow_abbrev=False,
    )
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("app", allow_abbrev=False, help="Open the interactive terminal app (the default).")
    load = actions.add_parser("load", allow_abbrev=False, help="Load a résumé file and show the profile summary.")
    load.add_argument("resume_file")
    traces = actions.add_parser("traces", allow_abbrev=False, help="Show the most recent model-call traces.")
    traces.add_argument("limit", nargs="?", default="")
    reset = actions.add_parser("reset", allow_abbrev=False, help="Archive the database and start fresh.")
    reset.add_argument("--yes", action="store_true", help="Do not ask for confirmation.")
    bench_parser = actions.add_parser("bench", allow_abbrev=False, help="Run the benchmark suites.")
    bench.add_arguments(bench_parser)
    _intake.add_commands(actions)
    _job_search.add_commands(actions)
    return parser


def _live_bench_preflight(settings: AppSettings) -> str | None:
    """D6: the bench-live gate, returned as a code so the benchmarks package never imports entrypoints."""
    try:
        preflight_live_bench(settings)
    except PreflightError as exc:
        return exc.code
    return None


def main(argv: Sequence[str] | None = None, *, ports: _job_search.CliPorts | None = None) -> int:
    """The single entry point: no arguments opens the terminal app; subcommands run directly."""
    raw = list(sys.argv[1:] if argv is None else argv)
    if not raw:
        return run_terminal_app()
    args = build_parser().parse_args(raw)
    action: str = args.action
    if action == "app":
        return run_terminal_app()
    if action == "load":
        settings = AppSettings()
        path = _clean_path(args.resume_file)
        if not path.is_file():
            print(f"File not found: {path}", file=sys.stderr)
            return 1
        try:
            candidate = load_resume(settings, path)
        except (DomainError, LLMError) as exc:
            print(_load_error_code(exc), file=sys.stderr)
            return 1
        print("Loaded and ready:")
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
    if action == "bench":
        return bench.run_benchmarks(args, live_settings=AppSettings, live_preflight=_live_bench_preflight)
    if action in _INTAKE_ACTIONS:
        return _intake.run(args)
    if action == "run" and ports is None:  # run and `run --resume`: fail before search/graph/model (D5)
        try:
            require_form_model(AppSettings(), forms_enabled=not args.no_form)
        except PreflightError as exc:
            print(exc.code, file=sys.stderr)
            return 2
    return _job_search.run(args, ports=ports)
