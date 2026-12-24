"""The one way in: ``start-workcopilot.sh`` runs this, and so does ``python -m job_automation``. It opens the page."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from job_automation.entrypoints import web
from job_automation.entrypoints.config import AppSettings, ConfigurationError


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m job_automation", description="WorkCopilot: use it from a page in your browser.",
        allow_abbrev=False,
    )  # fmt: skip
    parser.add_argument("--port", type=int, default=0, help="Local port (default: any free one).")
    parser.add_argument("--no-browser", action="store_true", help="Print the link instead of opening it.")
    args, unknown = parser.parse_known_args(sys.argv[1:] if argv is None else argv)
    if unknown:  # not repeated: it may name a file
        parser.error("there are no commands. Start it without any and use the page.")
    try:
        AppSettings()  # before the page opens, so a setting that no longer works is named here
    except ConfigurationError as exc:  # one line, no traceback
        print(exc, file=sys.stderr)
        return 2
    return web.serve(args.port, open_browser=not args.no_browser)
