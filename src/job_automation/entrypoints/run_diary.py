"""Anonymized Markdown run diary in the private data folder: what each run did and what went wrong.

Entries are built from an allow-list only: typed codes, counts, enum values, version constants, short posting hashes
and scrubbed public field labels. Exception messages, values, paths, prompts and model responses never enter an
entry. Every public method swallows its own failures, so a diary bug can never change how a run ends.
"""

from __future__ import annotations

import contextlib
import re
import threading
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, get_args

from job_automation.entrypoints.config import AppSettings
from job_automation.forms.application.service import FORM_VERSION
from job_automation.forms.ports import PageError, PageStep
from job_automation.infrastructure.llm.job_inference import JOB_MODEL_VERSION
from job_automation.infrastructure.llm.resume_parser import RESUME_EXTRACTION_VERSION
from job_automation.infrastructure.tracing.trace_sink import append_private
from job_automation.orchestration.run_edges import GRAPH_VERSION, OutcomeStatus
from job_automation.orchestration.run_ports import PostingOutcome, RunReport
from job_automation.shared.errors import source_frames
from job_automation.shared.llm import LLMSchemaError, SchemaFailure
from job_automation.tailoring.domain.documents import TAILORING_VERSION

_CODE: Final = re.compile(r"[A-Za-z0-9_]+(?::[A-Za-z0-9_.,-]+)*")
_KEY: Final = re.compile(r"[0-9a-f]{12}")
_RUN_ID: Final = re.compile(r"[A-Za-z0-9_-]{1,64}")
_URL: Final = re.compile(r"\bhttps?://\S+|\bwww\.\S+", re.IGNORECASE)
_EMAIL: Final = re.compile(r"\S+@\S+\.\S+")
_NUMBER: Final = re.compile(r"\+?\d[\d\s().-]{5,}\d")
_FIELD_ID: Final = re.compile(r"[A-Za-z_][A-Za-z0-9_.:\[\]-]{0,119}")
_SECTION: Final = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,31}")
_MAX_CODE, _MAX_LABEL, _MAX_OPTION, _MAX_OPTIONS, _MAX_FRAMES = 64, 120, 60, 40, 5
_HEADER: Final = (
    "# Run diary {month}\n\nAnonymized entries appended by every upload and search round: what happened and what "
    "went wrong. Postings appear only as `job#<hash>`.\n\n"
)
_VERSIONS: Final = (
    f"  - Versions: tailoring `{TAILORING_VERSION}`, job model `{JOB_MODEL_VERSION}`, graph `{GRAPH_VERSION}`, "
    f"form `{FORM_VERSION}`, résumé extraction `{RESUME_EXTRACTION_VERSION}`."
)


def code_of(value: object) -> str | None:
    """``value`` when it is shaped like a code; free text is never let through."""
    return value if isinstance(value, str) and len(value) <= _MAX_CODE and _CODE.fullmatch(value) else None


def _class_name(exc: BaseException) -> str:
    return code_of(type(exc).__name__) or "other"


def exception_code(exc: BaseException) -> str:
    """The typed code an exception carries, a ``ns:code`` message, else its class name."""
    if typed := code_of(getattr(exc, "code", None)):
        return typed
    message = code_of(exc.args[0]) if len(exc.args) == 1 else None
    return message if message and ":" in message else _class_name(exc)


def _chain(exc: BaseException) -> Iterator[BaseException]:
    """The exception, then its causes (bounded, so a cycle ends)."""
    current: BaseException | None = exc
    for _ in range(8):
        if current is None:
            return
        yield current
        current = current.__cause__ or (None if current.__suppress_context__ else current.__context__)


def _scrub(text: object, company: str, title: str, limit: int, *, numbers: bool = True) -> str:
    """Public page text with the posting's company and title, links, addresses and long numbers masked."""
    if not isinstance(text, str):
        return ""
    for secret, mask in ((company, "<company>"), (title, "<title>")):
        if secret.strip():
            text = re.sub(re.escape(secret.strip()), mask, text, flags=re.IGNORECASE)
    text = _EMAIL.sub("<email>", _URL.sub("<url>", text))
    text = _NUMBER.sub("<number>", text) if numbers else text
    text = " ".join(text.replace("|", "\\|").replace("`", "'").split())
    return text[: limit - 1] + "…" if len(text) > limit else text


def _field_lines(exc: BaseException, company: str, title: str) -> Iterator[str]:
    """The field a form failure names. Type-ahead suggestions derive from the typed value: counted, never shown."""
    if not isinstance(exc, PageError):
        return
    if exc.step in get_args(PageStep):
        yield f"step \"{exc.step}\""
    # a DOM id such as ``question_31234567002`` keeps its digits: masking them would hide the field it names
    numbered = isinstance(exc.field_id, str) and _FIELD_ID.fullmatch(exc.field_id) is not None
    for name, value in (
        ("id", _scrub(exc.field_id, company, title, _MAX_LABEL, numbers=not numbered)),
        ("label", _scrub(exc.label, company, title, _MAX_LABEL)),
        ("type", code_of(exc.kind)),
    ):
        if value:
            yield f"{name} \"{value}\""
    if exc.option_count is not None:
        yield f"options \"{exc.option_count}\" ({'type-ahead' if exc.typeahead else 'static'})"
    if exc.options and not exc.typeahead:
        texts = (_scrub(option, company, title, _MAX_OPTION) for option in exc.options[:_MAX_OPTIONS])
        yield "option texts \"" + "; ".join(text for text in texts if text) + "\""


def _model_output(exc: BaseException) -> Iterator[str]:
    failed = next((cause for cause in _chain(exc) if isinstance(cause, LLMSchemaError)), None)
    if failed is None:
        return
    section = getattr(failed, "section", None)
    if isinstance(section, str) and _SECTION.fullmatch(section):
        yield f"section `{section}`"
    if isinstance(failed.reason, SchemaFailure):
        yield f"schema reason `{failed.reason.value}`"
    if type(failed.completion_tokens) is int:
        yield f"completion tokens {failed.completion_tokens}"


def _label(key: str) -> str:
    return f"job#{key[:8]}" if _KEY.fullmatch(key) else "job#?"


def _issue(exc: BaseException, node: str, key: str, company: str, title: str) -> str:
    code, causes = exception_code(exc), [_class_name(cause) for cause in _chain(exc)][1:]
    lines = ["", f"### Issue `{code}` at `{code_of(node) or 'other'}`", ""]
    if key:
        lines.append(f"- Posting: `{_label(key)}`")
    lines.append(f"- Exception: `{_class_name(exc)}`" + (f" (from `{'`, `'.join(causes)}`)" if causes else ""))
    if frames := source_frames(exc.__traceback__, _MAX_FRAMES):
        lines.append("- Source: " + " ← ".join(f"`{path}:{line}` ({name})" for path, line, name in reversed(frames)))
    if output := ", ".join(_model_output(exc)):
        lines.append(f"- Model output: {output}")
    if fields := "; ".join(_field_lines(exc, company, title)):
        lines.append(f"- Field: {fields}")
    return "\n".join(lines)


def _row(posting: PostingOutcome) -> str:
    cells = (
        f"`{_label(posting.key)}`", posting.last_step, posting.status,
        f"`{code_of(posting.reason) or 'other'}`" if posting.reason else "-",
        code_of(posting.form_site) or "-", str(len(posting.documents)),
    )  # fmt: skip
    return "| " + " | ".join(cells) + " |"


@dataclass
class RunDiary:
    """Collects a run's failures and appends one Markdown block per run to ``<directory>/YYYY-MM.md``."""

    directory: Path | None  # None: the diary is off
    _issues: list[str] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def collect(self, exc: BaseException, node: str, key: str, company: str, title: str) -> None:
        with contextlib.suppress(Exception):
            self._issues.append(_issue(exc, node, key, company, title))

    def record_run(self, report: RunReport) -> None:
        with contextlib.suppress(Exception):
            counts = {status: report.count(status) for status in get_args(OutcomeStatus)}
            search = report.search
            lines = [
                f"- **Actual:** stopped `{report.stopped}`" + (f", error `{code_of(report.error) or 'other'}`."
                                                              if report.error else "."),
                f"  - Counts: {' · '.join(f'{name} {n}' for name, n in counts.items())}; "
                f"model calls {report.model_calls}.",
                f"  - Search: boards listed {search.boards_listed}; boards failed {search.boards_failed}; "
                f"descriptions fetched {search.descriptions_fetched}.",
                _VERSIONS,
            ]
            if report.postings:
                lines += ["", "| Posting | Last step | Status | Reason | Form site | Documents |",
                          "|---|---|---|---|---|---|", *map(_row, report.postings)]
            self._append("run", report.run_id, lines)

    def record_crash(self, run_id: str, exc: BaseException) -> None:
        with contextlib.suppress(Exception):
            self._append("run", run_id, [f"- **Actual:** the run ended on an unexpected `{_class_name(exc)}`."])

    def record_load(self, exc: BaseException | None, *, model_calls: int) -> None:
        """One upload: the profile was saved, or the error that ended it."""
        with contextlib.suppress(Exception):
            if exc is not None:
                self.collect(exc, "load", "", "", "")
            actual = "the profile was saved" if exc is None else f"error `{exception_code(exc)}`"
            load_id = datetime.now(UTC).strftime("load-%Y%m%dT%H%M%SZ")
            self._append("load", load_id, [f"- **Actual:** {actual}.", f"  - Model calls {model_calls}.", _VERSIONS])

    def _append(self, command: str, run_id: str, lines: Sequence[str]) -> None:
        issues, self._issues = self._issues, []
        if self.directory is None:
            return
        now = datetime.now(UTC)
        name = run_id if _RUN_ID.fullmatch(run_id) else "-"
        head = f"## {now:%Y-%m-%d %H:%M:%S} UTC · `{command}` · `{name}`"
        block = "\n".join([head, "", *lines, *issues]) + "\n\n"
        month = f"{now:%Y-%m}"
        append_private(
            self.directory, f"{month}.md", block.encode(), self._lock, header=_HEADER.format(month=month).encode()
        )


def build_run_diary(settings: AppSettings) -> RunDiary:
    """On exactly when tracing is on."""
    return RunDiary(settings.diary_dir() if settings.trace_enabled else None)
