"""The command line: the local page (the default), ``auto``, ``load`` and ``reset``.

  - ``python -m job_automation``  (the same as ``web``: a local page in your browser)
  - ``python -m job_automation load /path/to/resume.pdf``
  - ``python -m job_automation auto [--watch MINUTES]``
  - ``python -m job_automation reset [--yes]``
"""

from __future__ import annotations

import argparse
import contextlib
import re
import shlex
import shutil
import sys
import threading
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NoReturn

from job_automation.candidate.domain.intake import ROLE_EVIDENCE_REVIEW_CODE
from job_automation.candidate.domain.models import Candidate, Location, WorkAuthorization
from job_automation.entrypoints import _auto, _intake
from job_automation.entrypoints.bootstrap import RunCounters, build_intake_container
from job_automation.entrypoints.config import AppSettings, ConfigurationError
from job_automation.entrypoints.run_diary import build_run_diary, did_for_load
from job_automation.shared.errors import (
    CandidateNotReadyError,
    DomainError,
    OwnerNameRequiredError,
    SendReviewRequiredError,
)
from job_automation.shared.llm import LLMError, LLMPort

_ERROR_CODE = re.compile(r"[a-z_]+(:[a-z_]+)*")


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


def _location_text(location: Location | None) -> str:
    parts = (location.city, location.region, location.country) if location else ()
    return ", ".join(part for part in parts if part) or "(not set)"


def _authorization_text(fact: WorkAuthorization) -> str:
    sponsorship = {None: "", True: "/spon", False: "/no-spon"}[fact.requires_sponsorship]
    note = " (suggested from your résumé, not confirmed)" if fact.source == "resume_default" else ""
    return f"{fact.country_code}:{'yes' if fact.authorized else 'no'}{sponsorship}{note}"


def _missing_contact(candidate: Candidate) -> list[str]:
    info, where = candidate.personal_info, candidate.personal_info.location
    wanted = (
        ("first name", info.first_name), ("last name", info.last_name),
        ("street address", where and where.street), ("postal code", where and where.postal_code),
        ("profile link", candidate.links), ("phone", info.phone_number), ("email", info.email),
    )  # fmt: skip
    return [label for label, value in wanted if not value]


def format_profile_summary(candidate: Candidate | None) -> str:
    """Concise human-readable profile view."""
    if candidate is None:
        return "No profile loaded yet."
    info = candidate.personal_info
    name = " ".join(part for part in (info.first_name, info.middle_name, info.last_name) if part) or "(no name)"
    facts = candidate.application_profile.work_authorizations
    auths = ", ".join(map(_authorization_text, facts)) or "(not set)"
    roles = sum(len(emp.positions) for emp in candidate.employment)
    top_skills = ", ".join(s.name for s in candidate.skills[:10])
    extra_skills = f" (+{len(candidate.skills) - 10} more)" if len(candidate.skills) > 10 else ""
    lines = [
        f"  Name:       {name}",
        f"  Contact:    {info.email or '(no email)'} | {info.phone_number or '(no phone)'}",
        f"  Location:   {_location_text(info.location)}",
        f"  Work auth:  {auths}",
        f"  Experience: {roles} role(s), {len(candidate.projects)} project(s), {len(candidate.education)} education",
        f"  Skills ({len(candidate.skills)}): {top_skills}{extra_skills}",
    ]
    if missing := _missing_contact(candidate):
        lines.append(f"  Missing:    {', '.join(missing)} (a form that needs one will ask you)")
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
    raw = _intake.read_file(resume_path, settings.max_resume_bytes)
    diary, counters = build_run_diary(settings), RunCounters()

    def record(error: Exception | None) -> None:
        if diary is not None:
            diary.record_load(did_for_load(), error, model_calls=counters())

    try:
        service = build_intake_container(settings, llm_port=llm_port, counters=counters).service
        candidate, review = _intake.ingest_resume(
            service, raw, resume_path.name, _intake.latest_revision(service),
            owner_name=owner_name, ask=ask, private_lines=private_lines, released_lines=released_lines,
        )  # fmt: skip
        if review.role_evidence_requires_review:
            raise CandidateNotReadyError(ROLE_EVIDENCE_REVIEW_CODE)
    except SendReviewRequiredError:
        raise  # nothing was sent yet: the caller shows the lines and loads again
    except Exception as exc:
        record(exc)
        raise
    record(None)
    return candidate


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
        description="WorkCopilot: run with no arguments to use it from a page in your browser.",
        allow_abbrev=False,
    )
    actions = parser.add_subparsers(dest="action", required=True)
    web_cmd = actions.add_parser("web", allow_abbrev=False, help="Use WorkCopilot from a page in your browser.")
    web_cmd.add_argument("--port", type=int, default=0, help="Local port (default: any free one).")
    web_cmd.add_argument("--no-browser", action="store_true", help="Print the link instead of opening it.")
    load = actions.add_parser("load", allow_abbrev=False, help="Load a résumé file and show the profile summary.")
    load.add_argument("resume_file")
    load.add_argument("--name", help=_intake.OWNER_NAME_HELP)
    auto = actions.add_parser(
        "auto", allow_abbrev=False,
        help="Search, prepare and fill until nothing is left; stops for your approval, answers and Submit.",
    )
    auto.add_argument("--title", default="", help="One title phrase; omit to search the titles of your profile.")
    auto.add_argument("--location", default="", help="CC or 'City, Region, CC'; omit to use your profile.")
    auto.add_argument("--greenhouse-board", default=None, help="Debug: 1–5 board slugs instead of the catalog.")
    auto.add_argument("--watch", type=float, default=None, metavar="MINUTES", help="Keep searching at this interval.")
    reset = actions.add_parser("reset", allow_abbrev=False, help="Archive the database and start fresh.")
    reset.add_argument("--yes", action="store_true", help="Do not ask for confirmation.")
    return parser


def _web_command(args: argparse.Namespace) -> int:
    from job_automation.entrypoints import web  # noqa: PLC0415 - web imports this module

    AppSettings()  # before the page opens: `main` names a setting that no longer works
    return web.serve(args.port, open_browser=not args.no_browser)


def _auto_command(args: argparse.Namespace) -> int:
    """`run_auto` with the terminal's prompts; Ctrl-C stops it."""
    if args.watch is not None and args.watch <= 0:
        print("auto: invalid_arguments", file=sys.stderr)
        return 2
    settings = AppSettings()
    try:
        return _auto.run_auto(
            settings, _auto.TerminalPrompts(), _auto.print_event, threading.Event(),
            title=args.title, location=args.location, greenhouse_board=args.greenhouse_board,
            watch_minutes=args.watch,
        )  # fmt: skip
    except KeyboardInterrupt:
        print("\nStopped.")
        return 130


def _load_command(args: argparse.Namespace) -> int:
    settings = AppSettings()
    try:  # a missing cloud key or model is a config error, not an unavailable model
        settings.require_provider_key()
    except ValueError as exc:
        print(_load_error_code(exc), file=sys.stderr)
        return 2
    path = _clean_path(args.resume_file)
    if not path.is_file():
        print(f"File not found: {path}", file=sys.stderr)
        return 1
    try:  # plain input: end of input or Ctrl-C at the check of what gets sent must never read as "send"
        candidate = load_resume(settings, path, owner_name=args.name, ask=input if sys.stdin.isatty() else None)
    except (DomainError, LLMError) as exc:
        _report_load_error(exc)
        return 1
    except KeyboardInterrupt:
        print("\nStopped.")
        return 130
    confirmed = candidate.intake_status == "ready"
    print("Loaded and ready:" if confirmed else
          "Loaded. Open the page (`python -m job_automation`) to check your details and confirm them:")
    print(format_profile_summary(candidate))
    return 0


def _confirmed_reset() -> bool:
    try:
        return _intake.is_yes(input("Archive current database and reset profile? [y/N]: ").strip())
    except (EOFError, KeyboardInterrupt):
        return False


def _reset_command(args: argparse.Namespace) -> int:
    settings = AppSettings()
    if not args.yes and not _confirmed_reset():
        return 0
    backup = archive_database(settings)
    print(f"Archived database to: {backup}" if backup else "No database file found — already clean.")
    return 0


_COMMANDS: dict[str, Callable[[argparse.Namespace], int]] = {
    "web": _web_command,
    "auto": _auto_command,
    "load": _load_command,
    "reset": _reset_command,
}


def main(argv: Sequence[str] | None = None) -> int:
    """The single entry point: no arguments opens the local page."""
    # Plain input() holds the C stdin lock, so a review left waiting after Ctrl-C would block the exit.
    with contextlib.suppress(ImportError):  # readline reads without that lock; Windows has no readline
        import readline  # noqa: F401, PLC0415
    raw = list(sys.argv[1:] if argv is None else argv)
    try:
        args = build_parser().parse_args(raw or ["web"])
        return _COMMANDS[args.action](args)
    except ConfigurationError as exc:  # a setting left in .env that no longer works: one line, no traceback
        print(exc, file=sys.stderr)
        return 2
