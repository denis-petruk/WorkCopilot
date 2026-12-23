"""The command line: ``python -m job_automation`` opens the local page."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from typing import NoReturn

from job_automation.entrypoints import web
from job_automation.entrypoints.config import AppSettings, ConfigurationError


class _PrivateInputParser(argparse.ArgumentParser):
    """Reports argument errors by code only: argparse would echo rejected (possibly private) values."""

    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        self.exit(2, "invalid_arguments\n")


def main(argv: Sequence[str] | None = None) -> int:
    parser = _PrivateInputParser(
        prog="python -m job_automation", description="WorkCopilot: use it from a page in your browser.",
        allow_abbrev=False,
    )  # fmt: skip
    parser.add_argument("action", nargs="?", choices=["web"])
    parser.add_argument("--port", type=int, default=0, help="Local port (default: any free one).")
    parser.add_argument("--no-browser", action="store_true", help="Print the link instead of opening it.")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    try:
        AppSettings()  # before the page opens, so a setting that no longer works is named here
    except ConfigurationError as exc:  # one line, no traceback
        print(exc, file=sys.stderr)
        return 2
    return web.serve(args.port, open_browser=not args.no_browser)
