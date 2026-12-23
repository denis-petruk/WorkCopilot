"""The command line: ``python -m job_automation`` opens the local page (``web``); ``reset`` starts fresh."""

from __future__ import annotations

import argparse
import shutil
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NoReturn

from job_automation.entrypoints import web
from job_automation.entrypoints.config import AppSettings, ConfigurationError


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
    """Reports argument errors by code only: argparse would echo rejected (possibly private) values."""

    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        self.exit(2, "invalid_arguments\n")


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
    reset = actions.add_parser("reset", allow_abbrev=False, help="Archive the database and start fresh.")
    reset.add_argument("--yes", action="store_true", help="Do not ask for confirmation.")
    return parser


def _confirmed_reset() -> bool:
    """End of input or Ctrl-C never reads as a yes."""
    try:
        return input("Archive current database and reset profile? [y/N]: ").strip().casefold() in ("y", "yes")
    except (EOFError, KeyboardInterrupt):
        return False


def _reset(settings: AppSettings, *, confirmed: bool) -> int:
    if confirmed or _confirmed_reset():
        backup = archive_database(settings)
        print(f"Archived database to: {backup}" if backup else "No database file found — already clean.")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    args: Any = build_parser().parse_args(raw or ["web"])
    try:
        settings = AppSettings()  # before the page opens, so a setting that no longer works is named here
    except ConfigurationError as exc:  # one line, no traceback
        print(exc, file=sys.stderr)
        return 2
    if args.action == "reset":
        return _reset(settings, confirmed=args.yes)
    return web.serve(args.port, open_browser=not args.no_browser)
