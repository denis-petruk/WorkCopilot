"""Anonymized Markdown run diary: what each run did, what was expected and what actually happened.

Entries are built from an allow-list only: typed codes, counts, enum values, version constants, posting labels
(board slug + short hash) and scrubbed public field labels. Exception messages, values, paths, prompts and model
responses never enter an entry. Every public method swallows its own failures, so a diary bug or an unwritable
diary path can never change a run's outcome or exit status.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import threading
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Final, get_args

from job_automation.candidate.domain.intake import ROLE_EVIDENCE_REVIEW_CODE
from job_automation.forms.ports import PageStep
from job_automation.infrastructure.llm.job_inference import JOB_MODEL_VERSION
from job_automation.infrastructure.llm.resume_parser import RESUME_EXTRACTION_VERSION
from job_automation.infrastructure.llm.skill_relation_proposer import SKILL_RELATION_VERSION
from job_automation.infrastructure.tracing.trace_sink import append_private
from job_automation.jobs.application.pipeline import PipelinePorts, PostingOutcome, RunReport
from job_automation.jobs.ports import CATALOG_BOARDS
from job_automation.orchestration.run_edges import GRAPH_VERSION
from job_automation.shared.errors import CandidateNotReadyError, source_frames
from job_automation.shared.llm import LLMSchemaError, SchemaFailure
from job_automation.tailoring.domain.documents import TAILORING_VERSION

if TYPE_CHECKING:
    from job_automation.entrypoints.config import AppSettings

_CODE: Final = re.compile(r"[A-Za-z0-9_]+(?::[A-Za-z0-9_.-]+)*")
_UPPER: Final = re.compile(r"[A-Z][A-Z0-9_]+")
_CLASS: Final = re.compile(r"[A-Z][A-Za-z0-9]*(?:Error|Exception|Mismatch|Invalid|Cancelled|Overflow)")
_SLUG: Final = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_RUN_ID: Final = re.compile(r"[A-Za-z0-9_-]{1,64}")
_VERSION: Final = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
_LABELLED: Final = re.compile(r"\b(MISSING|ERROR):[^;,]*")  # a reason that carries a field label keeps its prefix
_URL: Final = re.compile(r"\bhttps?://\S+|\bwww\.\S+", re.IGNORECASE)
_EMAIL: Final = re.compile(r"\S+@\S+\.\S+")
_NUMBER: Final = re.compile(r"\+?\d[\d\s().-]{5,}\d")
_FIELD_ID: Final = re.compile(r"[A-Za-z_][A-Za-z0-9_.:\[\]-]{0,119}")
_PAGE_STEPS: Final = frozenset(get_args(PageStep))
_SRC: Final = re.compile(r"src/job_automation/[A-Za-z0-9_/]{1,200}\.py")
_FRAME_NAME: Final = re.compile(r"[A-Za-z0-9_<>?]{1,64}")
_SECTION: Final = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,31}")
_MAX_CODE, _MAX_LABEL, _MAX_OPTION, _MAX_OPTIONS, _MAX_FRAMES = 64, 120, 60, 40, 5


@dataclass(frozen=True)
class Did:
    """What the command was asked to do, already reduced to safe flags, and what it should end with."""

    command: str
    flags: tuple[str, ...] = ()
    expected: str = ""

    def text(self) -> str:
        return " ".join((self.command, *self.flags))


def expected_outcome(command: str, *, no_form: bool = False, no_submit: bool = False, resume: bool = False) -> str:
    """The outcome a command is expected to reach when nothing goes wrong."""
    if command == "load":
        return "the profile is saved with no review stop"
    if resume:
        return "the paused run continues to its stop"
    if no_form:
        return "every eligible posting gets its documents and no form opens"
    if no_submit:
        return "every eligible posting reaches `NO_SUBMIT`: its form is filled and the run stops before Submit"
    return "postings are filled up to the human Submit review; nothing is submitted without it"


def did_from_run_args(args: argparse.Namespace) -> Did:
    """The ``run`` flags that shape a run; free-text and path values are never copied."""
    flags: list[str] = []
    provider = getattr(args, "provider", None)
    if isinstance(provider, str) and _SLUG.fullmatch(provider):
        flags.append(f"--provider {provider}")
    board = getattr(args, "greenhouse_board", None)
    if board == CATALOG_BOARDS:
        flags.append("--greenhouse-board catalog")
    elif isinstance(board, str) and board:
        slugs = board.split(",")
        flags.append(f"--greenhouse-board {board}" if all(_SLUG.fullmatch(s) for s in slugs) else
                     "--greenhouse-board=<set>")
    for kind in getattr(args, "form_site", None) or ():
        flags.append(f"--form-site {kind}" if isinstance(kind, str) and _SLUG.fullmatch(kind) else
                     "--form-site=<set>")
    for name in ("title", "location"):
        if getattr(args, name, None) is not None:
            flags.append(f"--{name}=<set>")
    no_form, no_submit = bool(getattr(args, "no_form", False)), bool(getattr(args, "no_submit", False))
    if no_form:
        flags.append("--no-form")
    if no_submit:
        flags.append("--no-submit")
    limit = getattr(args, "max_postings", None)
    if type(limit) is int:
        flags.append(f"--max-postings {limit}")
    resume = getattr(args, "resume", None) is not None
    if resume:
        flags.append("--resume")
    expected = expected_outcome("run", no_form=no_form, no_submit=no_submit, resume=resume)
    return Did("run", tuple(flags), expected)


def did_for_load(provider: object) -> Did:
    """``load`` with its provider only: the résumé path is never copied."""
    flags = (f"--provider {provider}",) if isinstance(provider, str) and _SLUG.fullmatch(provider) else ()
    return Did("load", flags, expected_outcome("load"))


def posting_source(greenhouse_board: str | None) -> str:
    """One board slug labels its postings; several boards or a search provider use the provider name."""
    board = (greenhouse_board or "").strip()
    if board == CATALOG_BOARDS:
        return "catalog"
    if board and "," not in board and _SLUG.fullmatch(board):
        return board
    return "greenhouse" if board else "search"


def posting_label(source: str, key: str) -> str:
    return f"{source}#{hashlib.sha256(key.encode('utf-8')).hexdigest()[:8]}"


def _code(value: object, *, bare: bool) -> str | None:
    """An allow-listed code; ``bare`` admits a code without a ``:`` namespace (typed attributes only)."""
    if not isinstance(value, str) or not value or len(value) > _MAX_CODE or not _CODE.fullmatch(value):
        return None
    return value if bare or ":" in value else None


def _exception_code(exc: BaseException) -> str:
    """The typed code an exception carries, a ``ns:code`` message, else its class name."""
    typed = _code(getattr(exc, "code", None), bare=True)
    if typed is not None:
        return typed
    if len(exc.args) == 1:
        message = _code(exc.args[0], bare=False)
        if message is not None:
            return message
    return _class_name(exc)


def _class_name(exc: BaseException) -> str:
    name = type(exc).__name__
    return name if _CODE.fullmatch(name) and len(name) <= _MAX_CODE else "other"


def _chain(exc: BaseException) -> Iterator[BaseException]:
    """The exception, then its cause/context chain (bounded, cycle-safe)."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen and len(seen) < 8:
        seen.add(id(current))
        yield current
        current = current.__cause__ or (None if current.__suppress_context__ else current.__context__)


def _frames(exc: BaseException) -> tuple[tuple[str, int, str], ...]:
    """Package-relative frames, innermost last: those the error kept from where it was first raised (a rebuilt
    ``PageError``), else its own traceback's; anything not shaped like a ``src`` frame is dropped."""
    kept = getattr(exc, "frames", None)
    if isinstance(kept, tuple) and kept:
        valid = tuple(
            f for f in kept
            if isinstance(f, tuple) and len(f) == 3 and isinstance(f[0], str) and _SRC.fullmatch(f[0])
            and type(f[1]) is int and isinstance(f[2], str) and _FRAME_NAME.fullmatch(f[2])
        )  # fmt: skip
        if valid:
            return valid[-_MAX_FRAMES:]
    return source_frames(exc.__traceback__, _MAX_FRAMES)


def fingerprint(code: str, node: str, site: str) -> str:
    return hashlib.sha256(f"{code}|{node}|{site}".encode()).hexdigest()[:8]


def _scrub(text: object, company: str | None, title: str | None, limit: int, *, numbers: bool = True) -> str:
    """Public DOM text with the posting's company/title, links, addresses and (unless ``numbers`` is off) long
    numbers masked."""
    if not isinstance(text, str):
        return ""
    for secret, mask in ((company, "<company>"), (title, "<title>")):
        if secret and secret.strip():
            text = re.sub(re.escape(secret.strip()), mask, text, flags=re.IGNORECASE)
    text = _EMAIL.sub("<email>", _URL.sub("<url>", text))
    if numbers:
        text = _NUMBER.sub("<number>", text)
    text = " ".join(text.replace("|", "\\|").replace("`", "'").split())
    return text[: limit - 1] + "…" if len(text) > limit else text


def _reason(value: str | None) -> str | None:
    """A posting reason as a code: labelled reasons keep only their prefix."""
    if not value:
        return None
    reduced = _LABELLED.sub(r"\1", value)
    return _code(reduced, bare=True) or "other"


def _detail(value: str) -> str:
    """Only code-shaped tokens of a free-text detail survive."""
    kept: list[str] = []
    for token in re.split(r"[;,\s]+", _LABELLED.sub(r"\1", value)):
        if token and token not in kept and _code(token, bare=True) and (
            ":" in token or _UPPER.fullmatch(token) or _CLASS.fullmatch(token) or token in _PAGE_STEPS
        ):
            kept.append(token)
    return ", ".join(kept)


def _report_error(error: str) -> str | None:
    """``RunReport.error`` (``Type: message``) reduced to a code."""
    if not error:
        return None
    head, sep, tail = error.partition(": ")
    if not sep:
        return _code(error, bare=False) or "other"
    return _code(tail.strip(), bare=False) or (head if _CLASS.fullmatch(head) or head.isidentifier() else "other")


@dataclass
class _Issue:
    node: str
    code: str
    fingerprint: str
    label: str = ""
    key: str = ""
    exception: str = ""
    causes: tuple[str, ...] = ()
    frames: tuple[tuple[str, int, str], ...] = ()
    schema_reason: str = ""
    completion_tokens: int | None = None
    section: str = ""
    fields: tuple[tuple[str, str], ...] = ()


def _field_context(exc: BaseException, company: str | None, title: str | None) -> tuple[tuple[str, str], ...]:
    """Field context a form failure carries, when present: page step, id, label, type, option count and list kind,
    and the option texts of a static list only (a type-ahead list derives from the typed value)."""
    out: list[tuple[str, str]] = []
    step = getattr(exc, "step", None)
    if isinstance(step, str) and step in _PAGE_STEPS:
        out.append(("step", step))
    field_id = getattr(exc, "field_id", None)
    # A DOM id such as ``question_31234567002`` keeps its digits: masking them would hide the field it names.
    numbered = isinstance(field_id, str) and _FIELD_ID.fullmatch(field_id) is not None
    for value, name in (
        (_scrub(field_id, company, title, _MAX_LABEL, numbers=not numbered), "id"),
        (_scrub(getattr(exc, "label", None), company, title, _MAX_LABEL), "label"),
    ):
        if value:
            out.append((name, value))
    kind = _code(getattr(exc, "kind", None), bare=True)
    if kind:
        out.append(("type", kind))
    typeahead = getattr(exc, "typeahead", False) is True
    count = getattr(exc, "option_count", None)
    if type(count) is int and count >= 0:
        out += [("options", str(count)), ("list", "type-ahead" if typeahead else "static")]
    options = getattr(exc, "options", None)
    if not typeahead and isinstance(options, tuple | list) and options:
        texts = [_scrub(o, company, title, _MAX_OPTION) for o in options[:_MAX_OPTIONS]]
        out.append(("option texts", "; ".join(t for t in texts if t)))
    return tuple(out)


@dataclass
class RunDiary:
    """Collects a run's failures and appends one Markdown block per run to ``<directory>/YYYY-MM.md``."""

    directory: Path
    source: str = "search"
    _issues: list[_Issue] = field(default_factory=list)
    _seen: dict[int, BaseException] = field(default_factory=dict)  # keeps each collected exception alive for id()
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def start(self, greenhouse_board: str | None) -> None:
        """Begin a run: label its postings by board and forget anything collected before."""
        try:
            self.source = posting_source(greenhouse_board)
            self._issues, self._seen = [], {}
        except Exception:
            return

    def attach(self, pipeline: PipelinePorts) -> PipelinePorts:
        """Begin a run and route its failures here; any wiring problem leaves the pipeline unchanged."""
        try:
            self.start(pipeline.query.greenhouse_board)
            return replace(pipeline, on_failure=self.collect)
        except Exception:
            return pipeline

    def collect(
        self, exc: BaseException, node: str, key: str | None, company: str | None, title: str | None
    ) -> None:
        """``PipelinePorts.on_failure``: one structured issue per exception object."""
        try:
            if id(exc) in self._seen:
                return
            self._seen[id(exc)] = exc
            self._issues.append(self._issue(exc, node, key, company, title))
        except Exception:
            return

    def collected(self) -> tuple[_Issue, ...]:
        return tuple(self._issues)

    def record_run(self, did: Did | None, report: RunReport, *, prompt_version: str = "") -> None:
        try:
            issues = [*self._issues, *self._report_issues(report)]
            self._append(self._run_block(did, report, prompt_version, issues))
        except Exception:
            return
        finally:
            self._issues, self._seen = [], {}

    def record_crash(self, did: Did | None, run_id: str, exc: BaseException) -> None:
        try:
            self.collect(exc, "run", None, None, None)  # no-op when the graph already collected it
            self._append(self._crash_block(did, run_id, exc, list(self._issues)))
        except Exception:
            return
        finally:
            self._issues, self._seen = [], {}

    def record_load(self, did: Did | None, exc: BaseException | None, *, model_calls: int) -> None:
        """One ``load`` entry: saved, the role review stop, or the error that ended it (with its issue)."""
        try:
            self._issues, self._seen = [], {}
            load_id = datetime.now(UTC).strftime("load-%Y%m%dT%H%M%SZ")
            issues: list[_Issue] = []
            if exc is None:
                actual = "the profile was saved"
            else:
                code = _exception_code(exc)
                review = isinstance(exc, CandidateNotReadyError) and code == ROLE_EVIDENCE_REVIEW_CODE
                actual = f"review stop `{code}`" if review else f"error `{code}`"
                issues.append(self._issue(exc, "load:review" if review else "load:extract", None, None, None))
            calls = model_calls if type(model_calls) is int and model_calls >= 0 else 0
            lines = [
                *self._head(did or did_for_load(None), load_id),
                f"- **Actual:** {actual}.",
                f"  - Model calls {calls}.",
                f"  - Versions: résumé extraction `{RESUME_EXTRACTION_VERSION}`,"
                f" skill relations `{SKILL_RELATION_VERSION}`.",
            ]
            self._append(self._finish(lines, issues))
        except Exception:
            return

    def _issue(
        self, exc: BaseException, node: str, key: str | None, company: str | None, title: str | None
    ) -> _Issue:
        code = _exception_code(exc)
        step = _code(node, bare=True) or "other"
        frames = _frames(exc)
        site = f"{frames[-1][0]}:{frames[-1][2]}" if frames else "-"
        causes = tuple(_class_name(e) for e in list(_chain(exc))[1:])
        issue = _Issue(
            node=step, code=code, fingerprint=fingerprint(code, step, site),
            label=posting_label(self.source, key) if key else "", key=key or "",
            exception=_class_name(exc), causes=causes, frames=frames,
            fields=_field_context(exc, company, title),
        )  # fmt: skip
        schema = next((e for e in _chain(exc) if isinstance(e, LLMSchemaError)), None)
        if schema is not None:
            if isinstance(schema.reason, SchemaFailure):
                issue.schema_reason = schema.reason.value
            tokens = schema.completion_tokens
            if type(tokens) is int and 0 <= tokens <= 10_000_000:
                issue.completion_tokens = tokens
            section = getattr(schema, "section", None)
            if isinstance(section, str) and _SECTION.fullmatch(section):
                issue.section = section
        return issue

    def _report_issues(self, report: RunReport) -> list[_Issue]:
        """Parked and failed postings that no collected exception already explains."""
        covered = {issue.key for issue in self._issues if issue.key}
        out: list[_Issue] = []
        for posting in report.postings:
            if posting.status not in ("parked", "failed") or posting.key in covered:
                continue
            code = _reason(posting.reason) or str(posting.status)
            out.append(_Issue(
                node=posting.last_step, code=code, fingerprint=fingerprint(code, posting.last_step, "report"),
                label=posting_label(self.source, posting.key), key=posting.key,
            ))  # fmt: skip
        return out

    def _run_block(self, did: Did | None, report: RunReport, prompt_version: str, issues: Sequence[_Issue]) -> str:
        error = _report_error(report.error)
        reasons = ", ".join(f"`{r}`" for r in (_reason(x) for x in report.form_reasons) if r)
        actual = f"stopped `{report.stopped}`, last step `{report.last_step}`, form `{report.form_status}`"
        if reasons:
            actual += f" ({reasons})"
        if report.loop_stop:
            actual += f", loop `{report.loop_stop}`"
        if error:
            actual += f", error `{error}`"
        counts = " · ".join(f"{name} {value}" for name, value in report.counts.model_dump().items())
        version = prompt_version if _VERSION.fullmatch(prompt_version or "") else JOB_MODEL_VERSION
        lines = [
            *self._head(did, report.run_id),
            f"- **Actual:** {actual}.",
            f"  - Counts: {counts}; postings {len(report.postings)}; model calls {report.model_calls};"
            f" documents written {len(report.documents)}.",
            f"  - Search: boards listed {report.search.boards_listed}; boards failed {report.search.boards_failed};"
            f" descriptions fetched {report.search.descriptions_fetched}.",
            f"  - Versions: tailoring `{TAILORING_VERSION}`, job model `{version}`, graph `{GRAPH_VERSION}`,"
            f" résumé extraction `{RESUME_EXTRACTION_VERSION}`.",
        ]
        if report.postings:
            lines += [
                "",
                "| Posting | Last step | Status | Reason | Detail | Form site | Documents |",
                "|---|---|---|---|---|---|---|",
                *(self._row(p) for p in report.postings),
            ]
        return self._finish(lines, issues)

    def _crash_block(self, did: Did | None, run_id: str, exc: BaseException, issues: Sequence[_Issue]) -> str:
        lines = [
            *self._head(did, run_id),
            f"- **Actual:** the run ended on an unexpected `{_class_name(exc)}`; no report was written.",
        ]
        return self._finish(lines, issues)

    def _head(self, did: Did | None, run_id: str) -> list[str]:
        when = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
        rid = run_id if _RUN_ID.fullmatch(run_id or "") else "-"
        did = did or Did("run")
        return [
            f"## {when} · `{did.command}` · {'load' if did.command == 'load' else 'run'} `{rid}`",
            "",
            f"- **Did:** `{did.text()}`",
            f"- **Expected:** {did.expected or expected_outcome(did.command)}.",
        ]

    def _row(self, posting: PostingOutcome) -> str:
        cells = (
            f"`{posting_label(self.source, posting.key)}`", posting.last_step, posting.status or "-",
            f"`{r}`" if (r := _reason(posting.reason)) else "-",
            f"`{d}`" if (d := _detail(posting.detail)) else "-",
            _code(posting.form_site, bare=True) or "-", str(len(posting.documents)),
        )  # fmt: skip
        return "| " + " | ".join(cells) + " |"

    @staticmethod
    def _finish(lines: list[str], issues: Sequence[_Issue]) -> str:
        for issue in issues:
            lines += ["", f"### Issue `{issue.fingerprint}` · `{issue.code}` at `{issue.node}`", ""]
            if issue.label:
                lines.append(f"- Posting: `{issue.label}`")
            if issue.exception:
                causes = f" (from {', '.join(f'`{c}`' for c in issue.causes)})" if issue.causes else ""
                lines.append(f"- Exception: `{issue.exception}`{causes}")
            if issue.frames:
                lines.append("- Source: " + " ← ".join(f"`{path}:{line}` ({name})" for path, line, name in
                                                        reversed(issue.frames)))
            if issue.schema_reason or issue.completion_tokens is not None or issue.section:
                parts = [f"section `{issue.section}`"] if issue.section else []
                if issue.schema_reason:
                    parts.append(f"schema reason `{issue.schema_reason}`")
                if issue.completion_tokens is not None:
                    parts.append(f"completion tokens {issue.completion_tokens}")
                lines.append("- Model output: " + ", ".join(parts))
            if issue.fields:
                lines.append("- Field: " + "; ".join(f"{name} \"{value}\"" for name, value in issue.fields))
            if not issue.exception:
                lines.append("- From the run report (no exception).")
        return "\n".join(lines) + "\n\n"

    def _append(self, block: str) -> None:
        month = datetime.now(UTC).strftime("%Y-%m")
        header = (
            f"# Run diary {month}\n\n"
            "Anonymized entries appended by every `load` and `run`: what was done, what was expected and what"
            " actually happened. Postings appear only as `<board>#<hash>`.\n\n"
        ).encode()
        append_private(
            self.directory, f"{month}.md", block.encode("utf-8"), self._lock, tighten=True, header=header
        )


def build_run_diary(settings: AppSettings) -> RunDiary | None:
    """The run diary, on exactly when tracing is on; ``None`` when it is off or cannot be set up."""
    try:
        return RunDiary(settings.diary_dir()) if settings.trace_enabled else None
    except Exception:
        return None
