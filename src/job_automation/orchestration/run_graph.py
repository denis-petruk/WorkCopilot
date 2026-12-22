"""The compiled run graph behind ``run_pipeline`` (D1, D2, D3, D9): the only langgraph importer besides bootstrap.

P1 keeps today's behaviour: the same steps in the same order, expressed as nodes. Objects that are not
JSON primitives (postings, models, matches, the page batch) stay in the run's scratch session and the
run context; graph state carries keys and counters only (D4, D5).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import sqlite3
import threading
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, TypeVar
from urllib.parse import urlparse

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, interrupt
from pydantic import BaseModel

from job_automation.candidate.domain.privacy import redact_hard_pii
from job_automation.forms.application.service import FormCursor
from job_automation.forms.ports import PageError
from job_automation.jobs.application.pipeline import (
    GREENHOUSE_CANDIDATE_LIMIT,
    NEXT_STEPS,
    PAGE_SIZE,
    Batches,
    FormOutcome,
    OutcomeStatus,
    PipelinePorts,
    PostingOutcome,
    RunCounts,
    RunReport,
    Scored,
    Step,
    Stopped,
    TailoredPosting,
    dedupe_postings,
    is_skip,
    posting_key,
    precheck,
    precheck_route,
    prescreen,
    rank,
    resolve_jd,
    tailoring_job,
    with_posting_facts,
)
from job_automation.jobs.domain.models import Job, JobModel, JobSourceKey, MatchResult, ProviderPosting
from job_automation.jobs.domain.policies import PROVISIONAL_DRAFT, match_job
from job_automation.jobs.domain.sites import form_site
from job_automation.jobs.ports import InterruptHandler, PostingScratch, RunSession, SearchStats
from job_automation.orchestration.run_edges import (
    GRAPH_VERSION,
    MAX_REVISIONS,
    ArtifactRef,
    DocRef,
    LoopStop,
    OutcomeRecord,
    OutcomeRow,
    PostingState,
    RunState,
    loop_continues,
    loop_stop_reason,
    recursion_limit,
    route_after_captcha,
    route_after_doc_review,
    route_after_fetch,
    route_after_final_review,
    route_after_form,
    route_after_form_fill,
    route_after_record,
    route_after_resolve,
    route_after_score,
    route_after_tailor,
    sanitize_label,
)
from job_automation.resolve.domain.models import Parked
from job_automation.shared.errors import CandidateNotReadyError, DomainError, ExtractionInvalid, error_text
from job_automation.shared.llm import LLMSchemaError, LLMTimeout, LLMUnavailable
from job_automation.shared.llm_trace import RUN_TRACE, RUN_TRACE_KEYS, run_trace_fields
from job_automation.tailoring.application.files import (
    LetterRenderer,
    ResumeRenderer,
    document_files,
    writer_raw_files,
)
from job_automation.tailoring.application.service import TailoringService
from job_automation.tailoring.domain.documents import hard_flags, without_contact_header
from job_automation.tailoring.ports import Kind

if TYPE_CHECKING:
    from job_automation.forms.ports import PagePort
    from job_automation.tailoring.domain.documents import DocumentPair

_T = TypeVar("_T")
_M = TypeVar("_M", bound=BaseModel)
MODEL_UNAVAILABLE = "run:model_unavailable"  # rate limit or outage that outlasted the retries
CAPTCHA_SECONDS = 900  # how long a CAPTCHA may stay unsolved before the posting parks (security.md)
MAX_ROUNDS = 3  # question rounds per resolved posting (D21)
MAX_RETRIES = 3  # failed attempts of one posting before it parks RETRY_LIMIT (D13)
ParkNode = Literal["score_posting", "tailor", "form_fill"]
# Per-posting failures a bounded run parks before it goes on to the next posting (closed list, deny by default).
_PDF_PARKS: dict[str, str] = {
    "run:pdf_failed:charset": "tailor:pdf_charset",
    "run:pdf_failed:too_long": "tailor:pdf_too_long",
    "run:pdf_failed:empty": "tailor:pdf_empty",
}
_FORM_PARKS: dict[str, str] = {"option_not_found": "form:option_not_found", "field_missing": "form:field_missing"}
_STEP_PARKS: frozenset[str] = frozenset({
    "extract:timeout", "extract:schema_invalid", "tailor:timeout", "tailor:schema_invalid",
    *_PDF_PARKS.values(), *_FORM_PARKS.values(),
})


class ArtifactMismatch(DomainError):
    """A document's sha256 differs from the ref recorded for it: nothing is uploaded (fail-closed)."""

    code = "artifact_mismatch"


class NoRunLoop(DomainError):
    """A port was called before the facade attached its event loop (fail-closed)."""

    code = "run_loop_missing"


def gated_tailor(
    service: TailoringService,
    *,
    render_resume: ResumeRenderer,
    render_letter: LetterRenderer,
    trace: Callable[[dict[str, Any]], None] | None = None,
    prompt_version: str | None = None,
) -> Callable[[Job], Awaitable[TailoredPosting]]:
    """The run loop's tailor step: the A10-R30 gate, the posting's files (PDFs render before any write), writer_raw.

    Shared by bootstrap and the 07-run bench (one composition, no private copy).
    """

    async def tailor(job: Job) -> TailoredPosting:
        result = await service.gated(job)
        files: dict[str, str | bytes] = dict(
            document_files(result.pair, job, render_resume=render_resume, render_letter=render_letter, today=None)
        )
        files.update(writer_raw_files(result.raw))
        if result.raw is None and trace is not None:  # cache hit: no model call, still one row (keys only, no PII)
            trace({
                "ts": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
                "trace_id": uuid.uuid4().hex,
                "event": "tailor.cache_hit",
                "workflow": "tailoring",
                "node": "tailor",
                "trace_meta": {"node": "tailor"},
                **({"prompt_version": prompt_version} if prompt_version else {}),
                **run_trace_fields(),  # node and run_id from the graph's run context (ids only)
            })
        return TailoredPosting(
            files, result.resume_flags, result.letter_flags, result.outcome,
            hard_flags((*result.resume_flags, *result.letter_flags)), result.gate_calls, pair=result.pair,
        )  # fmt: skip

    return tailor


def owner_revise(
    service: TailoringService,
    *,
    target: Callable[[], tuple[Kind, tuple[str, ...]]],
    render_resume: ResumeRenderer,
    render_letter: LetterRenderer,
) -> Callable[[Job, str], Awaitable[TailoredPosting]]:
    """The user's revise at the document review: one targeted call on the chosen document (D26).

    The feedback is built here from the document's flags; the user's free text never reaches the writer.
    Outcome policy: always "revised"; the revised pair's hard flags are re-shown at the next document review.
    """

    async def revise(job: Job, key: str) -> TailoredPosting:
        kind, flags = target()
        feedback = "Fix these issues: " + ", ".join(flags) if flags else "Tighten the wording; keep every fact."
        pair = await service.revise(job, kind, feedback)
        files = dict(document_files(pair, job, render_resume=render_resume, render_letter=render_letter, today=None))
        both = (*pair.resume.flags, *pair.letter.flags)
        return TailoredPosting(
            files, pair.resume.flags, pair.letter.flags, "revised", hard_flags(both), 1, pair=pair
        )

    return revise


def _utc_in(seconds: int) -> str:
    return (datetime.now(UTC) + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _doc_kind(name: str) -> str | None:
    stem = name.lower()
    if stem.startswith("resume"):
        return "resume"
    if stem.startswith("letter"):
        return "letter"
    return "writer_raw" if "writer_raw" in stem else None


def _bounded_key(posting: ProviderPosting) -> str:
    # Different board IDs can share an employer URL; retain each admitted ordinal's own evidence key.
    source = posting.alias.source
    return hashlib.sha256(f"{source.provider}:{source.provider_job_id}".encode()).hexdigest()[:12]


class _MemoryLedger:
    """The submit ledger used when the ports carry none (tests only): one attempt per posting, as in production."""

    def __init__(self) -> None:
        self.reserved: set[str] = set()

    def reserve(self, idem_key: str, run_id: str, key: str) -> bool:
        if key in self.reserved:
            return False
        self.reserved.add(key)
        return True


def _digest(data: object) -> str:
    """sha256 of the canonical JSON of an artifact: the same on write and on read, whatever the file layout."""
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _json_ref(name: str, data: object) -> ArtifactRef:
    return {"relpath": name, "sha256": _digest(data)}


def _model(cls: type[_M], data: object) -> _M:
    """A domain model from its JSON dump (JSON mode turns lists back into the tuples the models declare)."""
    return cls.model_validate_json(json.dumps(data))


def _load_json(ports: PipelinePorts, key: str, ref: ArtifactRef) -> Any:
    """Read a JSON artifact back by ref; a missing or changed file is refused (fail-closed, D5)."""
    raw = ports.read(key, ref["relpath"]) if ports.read is not None else None
    if raw is None:
        raise ArtifactMismatch(f"artifact missing: {ref['relpath']}")
    data = json.loads(raw)
    if _digest(data) != ref["sha256"]:
        raise ArtifactMismatch(f"artifact sha256 differs from its recorded ref: {ref['relpath']}")
    return data


class _ScratchSession:
    """The private in-memory session used when the ports carry none."""

    def __init__(self) -> None:
        self._scratch: dict[str, PostingScratch] = {}
        self._pages: dict[str, PagePort] = {}

    def page(self, job_key: str) -> PagePort | None:
        return self._pages.get(job_key)

    def open_page(self, job_key: str, url: str) -> PagePort:
        raise NotImplementedError("pages are opened by the form stage, not through this session")

    def scratch(self, job_key: str) -> PostingScratch | None:
        return self._scratch.get(job_key)

    def keep(self, job_key: str, scratch: PostingScratch) -> None:
        self._scratch[job_key] = scratch

    def close(self) -> None:
        self._scratch.clear()
        self._pages.clear()


@dataclass
class _Run:
    """Run-scoped progress that the report is built from, also after a failure (never in graph state)."""

    ports: PipelinePorts
    batches: Batches
    session: RunSession
    max_requests: int
    outcomes: list[PostingOutcome] = field(default_factory=list)
    documents: list[str] = field(default_factory=list)
    batch_seen: set[str] = field(default_factory=set)
    calls: int = 0
    base_calls: int = 0  # dispatched model calls when this process started (report delta, R8)
    error: str = ""
    key: str = ""
    form: FormOutcome = field(default_factory=lambda: FormOutcome("not_run"))
    stopped: Stopped ="no_postings"
    nothing_left: bool = False
    step: Step = "search"
    evidence: Any = None
    next_step: str = ""
    started: bool = False
    profile: Any = None
    background: Any = None
    page: tuple[ProviderPosting, ...] = ()
    pages: AsyncIterator[tuple[ProviderPosting, ...]] | None = None
    ranked: list[Scored] = field(default_factory=list)
    job: Job | None = None
    gated: TailoredPosting | None = None
    parked: bool = False
    step_park: str | None = None  # `<step>:<code>` when a bounded run parked the active posting at tailor
    loop: asyncio.AbstractEventLoop | None = None
    pair: DocumentPair | None = None
    files: dict[str, str | bytes] = field(default_factory=dict)
    revisions: dict[str, int] = field(default_factory=dict)
    cursor: FormCursor | None = None
    ledger: Any = field(default_factory=_MemoryLedger)
    active: Scored | None = None  # the ranked posting being tailored and applied now
    handled: set[str] = field(default_factory=set)  # keys of tailored postings that were settled
    skipped_form: str | None = None  # `form:<status>:<code>` when the form step skipped or blocked the posting
    applied_elsewhere: bool = False  # the outcome store says another run already applied (D28)
    # parked postings of this process by identity: what resolve reopens (documents are the recorded ones, D21)
    kept: dict[str, tuple[Scored, Job, DocumentPair | None, dict[str, str | bytes], dict[str, int]]] = field(
        default_factory=dict
    )
    missing: list[str] = field(default_factory=list)  # labels the form revealed while resolving
    earlier: dict[str, str] = field(default_factory=dict)  # posting key -> identity (rebuilt from an earlier run)
    reserved: bool = False  # the submit reservation succeeded for the active posting (F6)
    sites: dict[str, str] = field(default_factory=dict)  # S35 D2: posting key -> FormSite.label() at screening
    site_kinds: dict[str, str] = field(default_factory=dict)  # posting key -> FormSite.kind (trace enum only)
    landed: dict[str, str] = field(default_factory=dict)  # posting key -> label of the opened form page
    tally: dict[str, int] = field(default_factory=dict)  # S35 D6: outcome status -> count of tailored postings
    duplicate_keys: set[str] = field(default_factory=set)  # S41 D3: keys of screened repeats (report only)
    duplicates: int = 0  # S41 D3: duplicate occurrences, including repeated hits for the same key
    screened_keys: set[str] = field(default_factory=set)  # report identities seen during this run
    trace_dropped: int = 0
    screened: int = 0
    eligible: int = 0
    site_filtered: int = 0
    loop_stop: LoopStop | Literal[""] = ""  # why the ranked loop ended (S35 D6)

    def count(self, status: str) -> None:
        self.tally[status] = self.tally.get(status, 0) + 1

    def reset_posting(self) -> None:
        self.reserved = False
        self.files, self.pair, self.revisions, self.cursor, self.job = {}, None, {}, None, None
        self.form, self.gated, self.parked, self.step_park = FormOutcome("not_run"), None, False, None
        self.skipped_form, self.applied_elsewhere = None, False

    def stamp(self) -> Any:
        return self.ports.versions() if self.ports.versions else None

    def verdict(self) -> tuple[OutcomeStatus, tuple[str, ...]]:
        """The tailored posting's outcome and reasons (D15)."""
        if self.skipped_form is not None:
            return "skipped", (self.skipped_form,)
        if self.form.status == "applied":
            return "applied", self.form.reasons
        if self.form.status == "parked":
            return "parked", self.form.reasons
        if self.form.status == "cancelled":
            return "cancelled", ()
        return "parked", ("NO_FORM",)  # tailored but no form stage ran: offered to resolve

    def persist(self, item: Scored, status: OutcomeStatus, reasons: tuple[str, ...], detail: str | None = None) -> None:
        store = self.ports.outcomes
        assert store is not None
        store.record(
            self.ports.run_id,
            item.identity,
            OutcomeRecord(
                status, ",".join(reasons) or None, detail, self.stamp(), tuple(self.doc_refs(item.key)), item.key
            ),
        )

    def fail(self, exc: BaseException) -> None:
        """A typed error while a tailored posting was in progress: record it failed, or parked after the cap (D13)."""
        item, store = self.active, self.ports.outcomes
        if item is not None and self.ports.max_postings is not None:
            self.next_step = NEXT_STEPS["error"]
            self.settle("failed", detail=type(exc).__name__)
            self.active = None
            return
        if item is None or store is None or self.ports.provisional:
            return
        if isinstance(exc, LLMUnavailable):  # an outage never uses up the posting's retries: nothing is recorded
            self.active = None
            return
        code = str(getattr(exc, "code", "") or type(exc).__name__)
        known = store.latest().get(item.identity)
        if self.reserved:  # the submit was reserved: it may have been clicked, so never retry (A20)
            status, reasons = "parked", ("SUBMIT_UNCONFIRMED",)
        elif known is not None and known.retries >= MAX_RETRIES:
            status, reasons = "parked", ("RETRY_LIMIT",)
        else:
            status, reasons = "failed", (code,)
        self.persist(item, status, reasons)  # type: ignore[arg-type]
        self.count(status)
        detail = exc.step if isinstance(exc, PageError) else code  # S31-D15: reason = code, detail = step
        self.settle(status, detail=detail)  # type: ignore[arg-type]
        self.active = None

    def already_applied(self) -> bool:
        """Re-read the store before the form acts: a posting applied meanwhile is skipped (D28)."""
        store, item = self.ports.outcomes, self.active
        if store is None or item is None:
            return False
        known = store.latest().get(item.identity)
        if known is None or known.outcome != "applied":
            return False
        self.form, self.applied_elsewhere, self.stopped = FormOutcome("applied"), True, "after_form"
        return True

    def verify_documents(self, state: RunState, key: str) -> None:
        expected = state["docs"].get(key)
        if expected is not None and expected != self.doc_refs(key):
            raise ArtifactMismatch(f"document sha256 differs from its recorded ref for {key}")

    def take_files(self, key: str, tailored: TailoredPosting, *, revised: bool) -> None:
        """Write a (re)tailored posting's files and keep them for the review payloads."""
        for name, data in tailored.files.items():
            self.ports.write(key, name, data)
            if f"{key}/{name}" not in self.documents:
                self.documents.append(f"{key}/{name}")
            self.files[name] = data
            if revised and (kind := _doc_kind(name)) is not None:
                self.revisions[kind] = self.revisions.get(kind, 1) + 1
        if tailored.pair is not None:
            self.pair = tailored.pair

    def doc_refs(self, key: str) -> list[DocRef]:
        refs: list[DocRef] = []
        for name, data in self.files.items():
            if (kind := _doc_kind(name)) is None:
                continue
            raw = data if isinstance(data, bytes) else data.encode()
            refs.append(
                {
                    "job_key": key,
                    "kind": kind,  # type: ignore[typeddict-item]
                    "revision": self.revisions.get(kind, 1),
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "relpath": f"{key}/{name}",
                }
            )
        return refs

    def path(self, key: str, kind: str) -> str | None:
        """The file the form uploads: the sha-checked absolute path (the PDF when there is one) in the run folder
        that holds the verified bytes; a changed or missing file is refused (P4b-F7, fail-closed)."""
        refs = [r for r in self.doc_refs(key) if r["kind"] == kind]
        ref = next((r for r in refs if r["relpath"].endswith(".pdf")), refs[0] if refs else None)
        if ref is None:
            return None
        if self.ports.locate is None:  # no stored run folder (tests, benches): the relative name as before
            return ref["relpath"]
        found = self.ports.locate(self.earlier.get(key), ref["relpath"])
        if found is None or hashlib.sha256(Path(found).read_bytes()).hexdigest() != ref["sha256"]:
            raise ArtifactMismatch(f"document sha256 differs from its recorded ref for {ref['relpath']}")
        return found

    def call(self, factory: Callable[[], Awaitable[_T]]) -> _T:
        """Run an async port on the facade's loop from a graph (sync) node thread and wait for it (R1)."""
        async def _await() -> _T:
            return await factory()

        if self.loop is None:  # fail closed: ports run only on the facade's loop (run_pipeline / resume_pipeline)
            raise NoRunLoop("the run graph must be driven through run_pipeline or resume_pipeline")
        return asyncio.run_coroutine_threadsafe(_await(), self.loop).result()

    def begin(self) -> None:
        if self.started:
            return
        self.started = True
        if (not_ready := self.ports.ready()) is not None:
            self.next_step = NEXT_STEPS["not_ready"]
            raise CandidateNotReadyError(not_ready)
        self.profile = self.ports.profile() if self.ports.profile else None
        self.background = self.ports.background() if self.ports.background else None  # read once per run
        self.pages = self.batches.pages()

    def settle(
        self, status: OutcomeStatus | Literal["document_ready"] | None, *,
        detail: str = "", reasons: tuple[str, ...] = (),
    ) -> None:
        """Report the tailored posting; the outranked ones follow in ``report`` once the run stops."""
        item = self.active
        assert item is not None
        gated = self.gated
        reason = (reasons[0] if reasons and reasons[0] else "parked") if status == "parked" else None
        if reason:
            detail = detail or f"{reason}; posting requires review"
        if not detail and item.match.detail.startswith("could not check"):
            detail = item.match.detail
        self.handled.add(item.key)
        self.outcomes.append(
            PostingOutcome(
                key=item.key,
                last_step=self.step,
                reason=reason,
                coverage=item.match.coverage,
                detail=detail,
                resume_flags=gated.resume_flags if gated else (),
                letter_flags=gated.letter_flags if gated else (),
                gate=gated.gate if gated else None,
                status=status,
                matched=len(item.match.matched),
                missing=len(item.match.missing),
                documents=tuple(sorted(self.files)),
                facts_dropped=gated.facts_dropped if gated else None,
            )
        )

    def outranked(self) -> list[PostingOutcome]:
        """Ranked postings no tailoring reached: reported, never persisted (D19)."""
        if not self.handled or self.ports.max_postings is not None:
            return []
        status: OutcomeStatus | None = "outranked" if self.ports.outcomes is not None else None
        return [
            PostingOutcome(key=r.key, last_step="match", reason="outranked", coverage=r.match.coverage, status=status)
            for r in self.ranked
            if r.key not in self.handled
        ]

    def report(self, requests: int) -> RunReport:
        next_key = f"after_form:{self.form.status}" if self.stopped == "after_form" else self.stopped
        if self.nothing_left and self.stopped == "no_postings":
            next_key = "nothing_left"
        if self.stopped == "after_form" and "NO_SUBMIT" in self.form.reasons:
            next_key = "after_form:no_submit"
        postings = dedupe_postings((*self.outcomes, *self.outranked()))
        if self.ports.max_postings is not None:
            # Public discovery order is the trace ordinal, not rank or completion order.
            by_key = {p.key: p for p in postings}
            cohort = [_bounded_key(posting) for posting in self.page]
            for key in cohort:
                if key not in by_key:
                    by_key[key] = PostingOutcome(
                        key=key, last_step="match" if key in self.screened_keys else "search", status="skipped",
                        reason="not_processed_after_error" if self.stopped == "error" else "not_processed",
                    )
            postings = tuple(by_key[key] for key in cohort)
        return RunReport(
            run_id=self.ports.run_id,
            last_step=self.step,
            stopped=self.stopped,
            form_status=self.form.status,
            form_reasons=self.form.reasons,
            error=self.error,
            postings=tuple(
                p.model_copy(
                    update={"form_site": self.sites.get(p.key, ""), "form_site_landed": self.landed.get(p.key, "")}
                )
                for p in postings
            ),
            documents=tuple(self.documents),
            jobspy_requests=requests,
            nothing_left=self.nothing_left,
            model_calls=self.ports.dispatched_calls() - self.base_calls if self.ports.dispatched_calls else self.calls,
            loop_stop=self.loop_stop,
            search=_search_stats(self.ports),
            counts=RunCounts(
                screened=self.screened,
                site_filtered=self.site_filtered,
                eligible=self.eligible,
                tailored=(
                    sum(p.status in ("document_ready", "parked", "cancelled") and p.key in self.handled
                        for p in postings)
                    if self.ports.max_postings is not None else len(self.handled)
                ),
                parked=sum(p.status == "parked" for p in postings),
                cancelled=(
                    sum(p.status == "cancelled" for p in postings)
                    if self.ports.max_postings is not None else self.tally.get("cancelled", 0)
                ),
                applied=self.tally.get("applied", 0),
                duplicates=self.duplicates,
            ),
            next_step=self._with_step_parks(
                self.next_step or NEXT_STEPS[next_key].format(run=self.ports.run_id, key=self.key), postings
            ),
        )

    def _with_step_parks(self, text: str, postings: Sequence[PostingOutcome]) -> str:
        """Bounded runs name each posting parked after a step failure (hashed keys only, no posting text)."""
        parks = [f"{p.key} ({p.reason})" for p in postings if p.status == "parked" and p.reason in _STEP_PARKS]
        if self.ports.max_postings is None or not parks:
            return text
        return f"{text} Parked after a step failure, the cohort went on: {', '.join(parks)}."


def _posting_state(key: str, identity: str, employer: str, route: str) -> PostingState:
    return {
        "job_key": key,
        "identity": identity,
        "employer": employer,
        "route": route,  # type: ignore[typeddict-item]
        "reason": None,
        "detail": None,
        "score": None,
        "artifacts": {},
    }


def _initial_state(
    run_id: str,
    *,
    interactive: bool = False,
    max_postings: int = 1,
    form_sites: frozenset[str] | None = None,
    no_submit: bool = False,
) -> RunState:
    return {
        "form_sites": None if form_sites is None else sorted(form_sites),
        "no_submit": no_submit,
        "interactive": interactive,
        "run_max_postings": max_postings,
        "graph_version": GRAPH_VERSION,
        "run_id": run_id,
        "page_offset": 0,
        "requests_used": 0,
        "batch_ref": None,
        "batch": [],
        "batch_index": 0,
        "postings": {},
        "ranked": [],
        "tailored_count": 0,
        "current": None,
        "gate": None,
        "hard_flags": [],
        "docs": {},
        "cursor": None,
        "review_rounds": 0,
        "doc_revisions": 0,
        "last_decision": None,
        "resolve_queue": [],
        "resolve_mode": "off",
        "resolve_rounds": 0,
        "outcomes": [],
        "calls": 0,
        "stopped": None,
        "error": None,
    }


def _compile(
    ports: PipelinePorts, max_requests: int, backoff: float, checkpointer: BaseCheckpointSaver[Any] | None
) -> tuple[CompiledStateGraph[Any, Any, Any, Any], _Run]:
    session = ports.session or _ScratchSession()
    batches = Batches(ports.search, ports.query, max_requests=max_requests, backoff=backoff, sleep=ports.sleep)
    run = _Run(ports, batches, session, max_requests)
    run.base_calls = ports.dispatched_calls() if ports.dispatched_calls else 0

    def no_submit(state: RunState) -> bool:
        # A resumed run may tighten a saved policy, never relax it.
        return ports.no_submit or state.get("no_submit", False)

    def handoff() -> dict[str, Any]:
        """The filled form is the owner's: only their own click submits it; nothing here clicks."""
        run.form, run.stopped = FormOutcome("cancelled", ("NO_SUBMIT",)), "after_form"
        if ports.on_form_ready is None:
            return {"last_decision": "cancel"}
        if ports.owner_submits and ports.outcomes is not None and run.active is not None:
            # written before the owner can click: a crash from here on never offers the posting again
            run.persist(run.active, "parked", ("SUBMIT_UNCONFIRMED",))
            run.reserved = True  # from here on no error may record it as something that is retried
        answer = ports.on_form_ready()
        if answer == "submitted":
            run.form = FormOutcome("applied", ("OWNER_SUBMITTED",))
            return {"last_decision": "applied"}
        if answer == "not_submitted":
            run.form = FormOutcome("parked", ("NOT_SUBMITTED",))
        elif answer == "stop":  # stopping is neither answer: the owner is asked next time
            run.form = FormOutcome("parked", ("SUBMIT_UNCONFIRMED",))
        return {"last_decision": "eof" if answer == "stop" else "cancel"}

    def resolve_opens(state: RunState) -> bool:
        """The resolve phase opens once the ranked loop is over (S35 D21); the same gate as the record node."""
        store = ports.outcomes
        return (
            state["last_decision"] != "eof"
            and ports.resolver is not None
            and store is not None
            and state.get("interactive", False)
            and bool(store.parked())
        )

    def fetch_page(state: RunState) -> dict[str, Any]:
        run.begin()
        assert run.pages is not None
        pages = run.pages
        while True:  # an empty page has nothing to score: the next one is read at once
            try:
                page = run.call(pages.__anext__)
            except StopAsyncIteration:
                run.stopped = "request_cap" if batches.capped else "no_postings"
                run.loop_stop = "requests_exhausted" if batches.capped else "no_more_results"
                # a fresh search (offset 0) that returned nothing; a resumed run does not search again
                run.nothing_left = not batches.capped and state["page_offset"] == 0
                if resolve_opens(state):  # S41: the pages are spent; parked postings are still offered
                    return {"resolve_mode": "select", "requests_used": batches.requests}
                return {"stopped": run.stopped, "requests_used": batches.requests}
            except (DomainError, ValueError, OSError) as exc:  # S41 D2: the JobSpy fetch failed; fail closed
                run.stopped, run.error = "error", error_text(exc)
                run.loop_stop = "error"
                return {"stopped": run.stopped, "error": run.error, "requests_used": batches.requests}
            if page:
                break
        if ports.max_postings is not None:
            # A board returns its public list in one response. Admit unique source IDs before any scoring.
            cohort: dict[JobSourceKey, ProviderPosting] = {}
            for posting in page:
                cohort.setdefault(posting.alias.source, posting)
                if len(cohort) == ports.max_postings:
                    break
            page = tuple(cohort.values())
        run.page = page
        keys = ([_bounded_key(p) for p in page] if ports.max_postings is not None else
                [hashlib.sha256(posting_key(p).encode()).hexdigest()[:12] for p in page])
        update: dict[str, Any] = {
            "batch": keys,
            "batch_index": 0,
            "ranked": [],
            "requests_used": batches.requests,
            "page_offset": state["page_offset"] + len(page),
        }
        if ports.read is not None:  # durable run: the page is stored, so a restart needs no new search (D5)
            name, dump = f"batch-{batches.requests}.json", [p.model_dump(mode="json") for p in page]
            ports.write("", name, dump)
            update["batch_ref"] = _json_ref(name, dump)
        return update

    def score_posting(state: RunState) -> dict[str, Any]:
        try:
            return score_one(state)
        except (DomainError, ValueError, OSError, PageError) as exc:
            _report_failure(ports, run, exc, run.key)  # names the scored posting; _execute's report is then a no-op
            if (reason := _park_reason(exc, "score_posting", run, ports)) is not None:  # 44e: park it, go on
                run.outcomes.append(PostingOutcome(key=run.key, last_step=run.step, status="parked", reason=reason))
                return {"batch_index": state["batch_index"] + 1, "calls": run.calls}
            if ports.max_postings is not None:
                run.outcomes.append(
                    PostingOutcome(key=run.key, last_step=run.step, status="failed", reason="scoring_failed")
                )
            raise

    def score_one(state: RunState) -> dict[str, Any]:
        index = state["batch_index"]
        posting = run.page[index]
        identity = posting_key(posting)
        key = run.key = state["batch"][index]
        run.step = "precheck"
        site = form_site(posting.apply_url)  # S35 D1: once per posting, from the URL only (0 calls)
        run.sites[key], run.site_kinds[key] = site.label(), site.kind
        run.screened += 1
        if key in run.screened_keys:
            run.duplicates += 1
            run.duplicate_keys.add(key)
        run.screened_keys.add(key)
        detail, jd, screened = "", "", False
        model: JobModel | None = None
        match: MatchResult | None = None
        artifacts: dict[str, ArtifactRef] = {}  # sha256 refs of what a restart reloads (durable runs only)
        store, stamp = ports.outcomes, run.stamp()
        if store is not None:  # D16-D18: applied / parked / failed-retry / re-evaluable skip / duplicate
            routed = precheck_route(posting, run.batch_seen, store.latest(), ports.applied, stamp)
            if routed.route in ("applied", "parked", "duplicate"):
                original = routed.original_reason
                kept = original if original is not None and is_skip(original) else "duplicate"
                skip = {"applied": "applied", "parked": original or "parked", "duplicate": kept}[routed.route]
                run.outcomes.append(
                    PostingOutcome(
                        key=key,
                        last_step="precheck",
                        reason=skip,
                        detail=f"{skip}; previously recorded" if routed.route != "applied" else "",
                        status="skipped" if routed.route == "duplicate" else routed.route,
                        original_reason=original,
                    )
                )
                return {"batch_index": index + 1, "calls": run.calls}
            reason = None
        else:
            reason = precheck(posting, run.batch_seen, ports.seen([identity]), ports.applied)
        if reason is None and state.get("form_sites") is not None and site.kind not in (state.get("form_sites") or []):
            run.site_filtered += 1  # S35 D3/D4: report-only, before any JD fetch or model call; never persisted
            run.outcomes.append(PostingOutcome(key=key, last_step="precheck", status="site_filtered"))
            return {"batch_index": index + 1, "calls": run.calls}
        if reason is None:
            run.step = "jd"
            found = run.call(lambda: resolve_jd(posting, ports.jd_page, ports.locate_jd, ports.describe))
            if found == "jd_unavailable":  # D3: transient detail failure, recorded failed so the next run retries
                run.outcomes.append(PostingOutcome(key=key, last_step="jd", status="failed", reason=found))
                if store is not None and not ports.provisional:  # unrecorded (legacy) also means retried
                    store.record(ports.run_id, identity, OutcomeRecord("failed", found, None, stamp, (), key))
                return {"batch_index": index + 1, "calls": run.calls}
            reason = found if is_skip(found) else None
            jd = found
        if reason is None:
            facts = posting.facts
            jd_file = {"title": facts.title, "company": facts.company, "text": jd}
            ports.write(key, "jd.json", jd_file)
            artifacts["jd.json"] = _json_ref("jd.json", jd_file)
            chunks = ports.chunk(jd)
            ports.write(key, "chunks.json", chunks.model_dump())
            run.step = "extract"
            reason = prescreen(chunks, run.profile, run.background) if run.profile else None
            screened = reason is not None
            cache = ports.cache if reason is None else None
            digest = ""
            if cache is not None:
                digest = ports.cache_input_digest(chunks) if ports.cache_input_digest else (
                    hashlib.sha256(jd.encode()).hexdigest()
                )
            cached = cache.get(digest, ports.prompt_version) if cache is not None else None
            if reason is None and cached is None:
                run.calls += 1
                try:
                    token = RUN_TRACE.set(("extract", ports.run_id))
                    ordinal = {} if ports.max_postings is None else {"posting_ordinal": index + 1}
                    trace_keys = RUN_TRACE_KEYS.set(ordinal)
                    try:
                        model = run.call(lambda: ports.extractor.extract(chunks))
                    finally:
                        RUN_TRACE_KEYS.reset(trace_keys)
                        RUN_TRACE.reset(token)
                    # Cache extraction only, before binding each posting's facts or candidate authorization.
                    if cache is not None:
                        cache.put(digest, ports.prompt_version, model)
                except ExtractionInvalid as exc:
                    reason, detail = "extraction_invalid", exc.code
                    if exc.raw and ports.max_postings is None:
                        ports.write(key, "extract_raw.txt", exc.raw)
            elif cached is not None:
                model = cached
            if reason is None and model is not None:
                had_countries = bool(model.countries)
                model = with_posting_facts(model, facts)
                if not had_countries and model.countries and ports.trace is not None:  # S41 D8: non-PII row
                    try:
                        ports.trace({
                            "ts": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
                            "trace_id": uuid.uuid4().hex,
                            "event": "country_inherited",
                            "workflow": "run",
                            "node": "extract",
                            "run_id": ports.run_id,
                        })
                    except Exception:
                        run.trace_dropped += 1
                        logging.getLogger(__name__).warning("Trace writes dropped: %d", run.trace_dropped)
        if reason is None and model is not None:
            job_file = model.model_dump(mode="json")
            ports.write(key, "job.json", job_file)
            artifacts["job.json"] = _json_ref("job.json", job_file)
            run.step, run.evidence = "match", run.evidence or ports.evidence()
            if ports.provisional:
                match = match_job(model, run.evidence, run.background, draft_country=ports.query.country_code)
            else:
                match = match_job(model, run.evidence, run.background)
            match_file = match.model_dump(mode="json")
            ports.write(key, "match.json", match_file)
            artifacts["match.json"] = _json_ref("match.json", match_file)
            reason = match.reason
        update: dict[str, Any] = {"batch_index": index + 1, "calls": run.calls}
        draft = ports.provisional and match is not None and match.detail == PROVISIONAL_DRAFT
        if (draft or reason is None) and model is not None and match is not None:
            if not draft:
                run.eligible += 1
            session.keep(key, PostingScratch(index, posting, identity, jd, model, match))
            update["ranked"] = [*state["ranked"], key]
            if ports.read is not None:
                route = match.reason if draft and match.reason is not None else "proceed"
                entry = _posting_state(key, identity, posting.facts.company, route)
                entry["artifacts"] = artifacts
                update["postings"] = {**state["postings"], key: entry}
            return update
        detail = detail or (match.detail if match else "") or (reason or "skipped")
        run.outcomes.append(
            PostingOutcome(
                key=key,
                last_step=run.step,
                reason=reason,
                detail=detail,
                status="skipped" if store or ports.max_postings is not None else None,
                matched=len(match.matched) if match else 0,
                missing=len(match.missing) if match else 0,
                prescreen=screened,
            )
        )
        if ports.provisional:
            return update  # No candidate history, resolve queue, or replayable state for a provisional search.
        if store is not None:
            store.record(
                ports.run_id, identity, OutcomeRecord("skipped", reason, detail or None, stamp, (), key)
            )
        elif ports.record is not None:
            ports.record(identity, posting.apply_url, "skipped", reason, ports.run_id)
        return update

    def rank_node(state: RunState) -> dict[str, Any]:
        scored: list[Scored] = []
        for key in state["ranked"]:
            kept = session.scratch(key)
            if kept is not None:
                scored.append(Scored(kept.index, kept.posting, kept.identity, key, kept.jd, kept.model, kept.match))
        run.ranked = rank(scored, ports.rank_scheme)
        return {"ranked": [r.key for r in run.ranked], "current": run.ranked[0].key}

    def tailor(state: RunState) -> dict[str, Any]:
        item = next(r for r in run.ranked if r.key == state["current"])
        run.active, run.key = item, item.key
        run.reset_posting()
        key = item.key
        run.job = job = tailoring_job(item.posting, item.jd, item.model)
        run.step, run.calls = "tailor", run.calls + 1
        async def traced() -> Any:
            token = RUN_TRACE.set(("tailor", ports.run_id))  # the writer's trace rows read node and run_id here
            meta: dict[str, str | bool | int] = {"form_site_kind": run.site_kinds.get(key, "unknown")}
            if ports.max_postings is not None:
                meta["posting_ordinal"] = item.index + 1  # discovery order, independent of rank
            keys = RUN_TRACE_KEYS.set(meta)
            try:
                return await ports.tailor(job)
            finally:
                RUN_TRACE_KEYS.reset(keys)
                RUN_TRACE.reset(token)

        gated: TailoredPosting | None = None
        try:
            tailored = run.call(traced)
        except (DomainError, ValueError, PageError) as exc:
            if (reason := _park_reason(exc, "tailor", run, ports)) is None:
                raise  # run-level: _execute reports it and stops the run
            _report_failure(ports, run, exc)  # the same diary issue as a run-ending failure, once
            run.step_park, run.parked, run.stopped = reason, True, "after_tailoring"  # 44e: no files are written
            route = "parked"
        else:
            gated = tailored if isinstance(tailored, TailoredPosting) else None
            files: Mapping[str, str | bytes] = tailored.files if isinstance(tailored, TailoredPosting) else tailored
            if ports.max_postings is not None and (
                gated is None or (gated.gate != "parked" and not files.get("resume.pdf"))
            ):
                raise ValueError("run:unverified_documents")
            run.calls += gated.gate_calls if gated else 0
            if ports.max_postings is not None:
                allowed = {"resume.txt", "resume.pdf", "letter.txt", "letter.pdf"}
                files = {name: data for name, data in files.items() if name in allowed}
            for name, data in files.items():
                ports.write(key, name, data)
                run.documents.append(f"{key}/{name}")
            run.gated = gated
            run.files, run.pair = dict(files), gated.pair if gated else None
            run.parked = gated is not None and gated.gate == "parked"
            run.step, run.stopped = "tailored", "after_tailoring"
            # A provisional draft goes straight to record, never through a form or document interrupt.
            route = "parked" if ports.provisional else "proceed"
            if gated is not None and run.parked:  # D15: no browser, no record for a parked posting
                if ports.max_postings is None:
                    run.form = FormOutcome("parked", tuple(f"DOCS:{flag}" for flag in gated.hard))
                    run.step, run.stopped = "form", "after_form"
                route = "parked"
        entry = _posting_state(key, item.identity, item.posting.facts.company, route)
        known = state["postings"].get(key)
        postings = {key: entry}
        if ports.read is not None:  # durable run: the scored postings keep their artifact refs for a restart
            entry["artifacts"] = known["artifacts"] if known is not None else {}
            postings = {**state["postings"], key: entry}
        return {
            "postings": postings,
            "calls": run.calls,
            "gate": gated.gate if gated else None,
            "hard_flags": list(gated.hard) if gated else [],
            "docs": {**state["docs"], key: run.doc_refs(key)},
            "cursor": None,
            "review_rounds": 0,
            "doc_revisions": 0,
            "last_decision": None,
        }

    def form(state: RunState) -> dict[str, Any]:
        if ports.form is None or run.job is None:
            return {"last_decision": None}
        run.step = "form"
        form_port, job, key = ports.form, run.job, run.key
        if no_submit(state):  # the legacy callback cannot separate filling from submission
            run.form = FormOutcome("cancelled", ("NO_SUBMIT",))
        else:
            run.form = run.call(lambda: form_port(job, key))
        run.stopped = "after_form"
        if run.form.status == "cancelled":  # a cancelled posting is offered again on the next run
            run.count("cancelled")
            run.settle("cancelled" if ports.outcomes is not None else None)
        return {"last_decision": run.form.status}

    def doc_review(state: RunState) -> dict[str, Any]:
        key = state["current"] or run.key
        employer = state["postings"][key]["employer"] if key in state["postings"] else ""
        decision = interrupt(  # first: nothing before it has a side effect (D6)
            {
                "kind": "doc_review",
                "job_key": key,
                "employer": sanitize_label(employer),
                "gate": state["gate"] or "passed",
                "flags": [sanitize_label(f) for f in state["hard_flags"]],
                "hints": [],
                "documents": run.doc_refs(key),
                "revisions_used": state["doc_revisions"],
            }
        )
        update: dict[str, Any] = {"last_decision": decision if isinstance(decision, str) else None}
        if decision == "skip":  # the owner does not want this posting: recorded, never offered again
            run.skipped_form = "OWNER_SKIPPED"
        if decision == "revise":
            update["doc_revisions"] = state["doc_revisions"] + 1
            if ports.revise is not None and run.job is not None and state["doc_revisions"] < MAX_REVISIONS:
                revise_port, job = ports.revise, run.job
                run.calls += 1
                revised = run.call(lambda: revise_port(job, key))
                run.take_files(key, revised, revised=True)
                update.update(
                    calls=run.calls,
                    gate=revised.gate,
                    hard_flags=list(revised.hard),
                    docs={**state["docs"], key: run.doc_refs(key)},
                )
        return update

    def form_fill(state: RunState) -> dict[str, Any]:
        steps, job, pair, key = ports.form_steps, run.job, run.pair, state["current"] or run.key
        if run.already_applied():  # D28: an old thread never fills a posting another run applied
            return {"last_decision": "applied"}
        if steps is None or job is None or pair is None:
            raise ValueError("the form step needs the reviewed document pair")
        run.verify_documents(state, key)
        run.step = "form"
        page = session.page(key) or session.open_page(key, job.apply_page)
        run.landed[key] = form_site(job.apply_page).label()  # S35: the page the form step opened
        recheck = state["last_decision"] == "changes"
        resume_path, letter_path = run.path(key, "resume") or "", run.path(key, "letter")
        redacted_resume, _ = redact_hard_pii(without_contact_header(pair.resume.text))
        cursor = run.cursor

        async def _fill_traced() -> Any:
            token = RUN_TRACE.set(("form_fill", ports.run_id))
            meta: dict[str, str | bool | int] = {"form_site_kind": run.site_kinds.get(key, "unknown")}
            if ports.max_postings is not None and run.active is not None:
                meta["posting_ordinal"] = run.active.index + 1  # S44B: the same ordinal as extract and tailor
            keys_tok = RUN_TRACE_KEYS.set(meta)
            try:
                return await steps.fill(
                    page,
                    job,
                    pair,
                    cursor,
                    resume_path=resume_path,
                    letter_path=letter_path,
                    recheck=recheck,
                    resume_context=redacted_resume,
                )
            finally:
                RUN_TRACE_KEYS.reset(keys_tok)
                RUN_TRACE.reset(token)

        try:
            step = run.call(_fill_traced)
        except (DomainError, ValueError, PageError) as exc:
            if (reason := _park_reason(exc, "form_fill", run, ports)) is None:
                raise  # run-level: _execute reports it and stops the run
            _report_failure(ports, run, exc)  # the same diary issue as a run-ending failure, once
            # 44e: the next posting has its own key, so the session opens its own page (never this half-filled one)
            run.form, run.stopped = FormOutcome("parked", (reason,)), "after_form"
            return {"last_decision": "parked"}
        run.cursor = live = step.cursor
        decision: str = step.status
        if step.status == "captcha":
            run.cursor = live = replace(live, captcha_deadline=_utc_in(CAPTCHA_SECONDS))
        elif step.status in ("parked", "skipped", "blocked"):
            code = step.reasons[0].split(":")[0] if step.reasons else step.status
            reasons = step.reasons if step.status == "parked" else (f"{step.status}:{code}",)
            if code in ("cookie_blocked", "stuck_no_progress"):
                reasons = (f"form:{code}",)
            missing = [r.partition(":")[2] for r in step.reasons if r.startswith("MISSING:")]
            if (
                step.status == "parked"
                and missing
                and state["resolve_mode"] == "ask_current"
                and state.get("resolve_rounds", 0) < MAX_ROUNDS
            ):  # D21: a newly revealed missing fact is asked while resolving (<= 3 rounds), then refilled
                run.missing, decision = missing, "missing_fact"
            else:
                run.form, run.stopped = FormOutcome("parked", reasons), "after_form"
                if step.status != "parked":
                    run.skipped_form = f"form:{step.status}:{code}"  # D15: skipped, re-evaluated on a profile change
        return {
            "cursor": {
                "page_index": live.page_index,
                "filled_pages": list(live.filled_pages),
                "phase": live.phase,
                "captcha_deadline": live.captcha_deadline,
            },
            "last_decision": decision,
            "review_rounds": state["review_rounds"] + (1 if recheck else 0),
        }

    def captcha(state: RunState) -> dict[str, Any]:
        cursor = state["cursor"]
        key = state["current"] or run.key
        host = urlparse(run.job.apply_page).hostname if run.job is not None else ""
        decision = interrupt(
            {
                "kind": "captcha",
                "job_key": key,
                "host": sanitize_label(host or ""),
                "page_index": cursor["page_index"] if cursor else 0,
                "deadline": (cursor["captcha_deadline"] if cursor else None) or "",
            }
        )
        return {"last_decision": decision if isinstance(decision, str) else None}

    def final_review(state: RunState) -> dict[str, Any]:
        cursor = state["cursor"]
        if no_submit(state):  # cancel before prompting for submission
            return handoff()
        decision = interrupt(
            {
                "kind": "final_review",
                "job_key": state["current"] or run.key,
                "pages": len(cursor["filled_pages"]) if cursor else 0,
                "unresolved_labels": [],
                "round": state["review_rounds"],
            }
        )
        return {"last_decision": decision if isinstance(decision, str) else None}

    def submit(state: RunState) -> dict[str, Any]:
        steps, cursor, key = ports.form_steps, run.cursor, state["current"] or run.key
        page = session.page(key)
        if run.already_applied():  # D28
            return {"last_decision": "applied"}
        if steps is None or cursor is None or page is None:
            raise ValueError("submit needs an open form page")
        run.stopped = "after_form"
        if no_submit(state):  # automatic mode must stop before reserving a submission too
            return handoff()
        if state["last_decision"] != "submit" and cursor.phase != "submitting":  # defence in depth
            run.form = FormOutcome("parked", ("NOT_AUTHORIZED",))
            return {"last_decision": "blocked"}
        idem = hashlib.sha256(f"{ports.run_id}|{key}|submit".encode()).hexdigest()
        ledger = ports.submit_ledger or run.ledger
        if not ledger.reserve(idem, ports.run_id, key):  # reserved before the click (D22): never click twice
            run.form = FormOutcome("parked", ("SUBMIT_UNCONFIRMED",))
            return {"last_decision": "unconfirmed"}
        run.reserved = True
        approved = replace(cursor, phase="submitting") if state["last_decision"] == "submit" else cursor
        done = run.call(lambda: steps.submit(page, approved))
        if done.status == "applied":
            run.form = FormOutcome("applied")
        else:
            reasons = ("SUBMIT_UNCONFIRMED",) if done.status == "unconfirmed" else done.reasons or (done.status,)
            run.form = FormOutcome("parked", tuple(reasons))
        return {"last_decision": done.status}

    def record(state: RunState) -> dict[str, Any]:
        item = run.active
        assert item is not None
        if state.get("interactive", False) and not run.parked:
            run.step, run.stopped = "form", "after_form"
            if run.form.status == "not_run":
                run.form = _undecided(state)
        status, reasons = run.verdict()
        if ports.max_postings is None:
            run.count(status)
        resolving = state["resolve_mode"] == "ask_current"  # a parked posting being resolved: the loop is over (D21)
        update: dict[str, Any] = {} if resolving else {"tailored_count": state["tailored_count"] + 1}
        store = ports.outcomes
        if not ports.provisional and store is not None and status == "parked" and run.job is not None:
            run.kept[item.identity] = (item, run.job, run.pair, dict(run.files), dict(run.revisions))
        if ports.max_postings is not None and run.step_park is not None:  # 44e: tailoring failed for this posting
            run.settle("parked", reasons=(run.step_park,))
            run.next_step = "Tailoring failed for a posting; it was parked and the cohort went on. No form was opened."
        elif ports.max_postings is not None:
            assert run.gated is not None
            if run.parked:
                run.settle("parked", reasons=tuple(f"DOCS:{flag}" for flag in run.gated.hard))
            elif run.form.status == "not_run":
                run.settle("document_ready")
            else:  # S44B: the form stage ran; its outcome is the posting's verdict, never persisted
                run.settle(status, reasons=reasons, detail=",".join(reasons or run.form.reasons))  # keeps NO_SUBMIT
            if run.form.status == "not_run":
                run.next_step = "Review the document checks and files listed in report.json. No form was opened."
            elif "NO_SUBMIT" in run.form.reasons:
                run.next_step = NEXT_STEPS["after_form:no_submit"]
            else:
                run.next_step = NEXT_STEPS["after_form:parked"].format(run=ports.run_id, key=item.key)
        elif ports.provisional:
            run.next_step = "Provisional draft only. Confirm work authorization and sponsorship before any form."
            if run.parked:
                run.next_step += " Document checks also require review."
            run.settle("skipped", detail=PROVISIONAL_DRAFT)
        elif store is None:  # legacy path (R6): a cancelled or gate-parked posting is not recorded
            run.settle(None)
            if run.form.status != "cancelled" and not run.parked and ports.record is not None:
                ports.record(item.identity, item.posting.apply_url, "tailored", None, ports.run_id)
        else:
            run.settle(status, reasons=reasons)
            if status != "cancelled":  # a cancelled posting is offered again on the next run
                if not run.applied_elsewhere:
                    run.persist(item, status, reasons)
                row: OutcomeRow = {
                    "job_key": item.key,
                    "outcome": status,
                    "reasons": list(reasons),
                    "original_reason": None,
                    "step": run.step,
                    "form_site": run.sites.get(item.key, ""),
                    "form_site_landed": run.landed.get(item.key, ""),
                }
                update["outcomes"] = [row]
        run.active = None
        if resolving:
            ended = state["last_decision"] == "eof"
            rest = state["resolve_queue"][1:]
            update.update(resolve_queue=rest, current=None, last_decision="eof" if ended else "next")
            return update
        rest = [k for k in state["ranked"] if k != item.key]
        update.update(ranked=rest, current=rest[0] if rest else None)
        cap, filled = state.get("run_max_postings", 1), state["tailored_count"] + 1  # a park still uses a slot (D5)
        requests_left, eof = max_requests - batches.requests, state["last_decision"] == "eof"
        update["requests_left"] = requests_left  # S41 D1: read by route_after_record
        more_queued = filled < cap and not eof and bool(rest)  # queued postings need no request (S41 D1)
        loop_over = not (more_queued or loop_continues(filled, cap, requests_left, eof))
        if ports.max_postings is not None and not rest:  # never refill an exhausted cohort
            update["stopped"] = run.stopped
            run.loop_stop = "quota_met" if filled == cap else "no_more_results"
            return update
        if loop_over:  # S41 D6: the explicit cause the ranked loop ended
            stop = loop_stop_reason(filled=filled, cap=cap, requests_left=requests_left, eof=eof, error=False)
            if stop is not None:
                run.loop_stop = stop
        if (
            loop_over
            and state["last_decision"] != "eof"
            and ports.resolver is not None
            and store is not None
            and state.get("interactive", False)
            and store.parked()
        ):
            update["resolve_mode"] = "select"  # D21: parked postings (this and earlier runs) are offered to resolve
        return update

    def resolve(state: RunState) -> dict[str, Any]:
        resolver, store = ports.resolver, ports.outcomes
        assert resolver is not None and store is not None
        if state["resolve_mode"] == "select":
            listed: list[Any] = []
            for entry in resolver.pending(store.parked()):
                listed.append(
                    {
                        "job_key": entry["job_key"],
                        "employer": sanitize_label(entry["employer"]),
                        "reasons": [sanitize_label(r) for r in entry["reasons"]],
                        "resumable": bool(entry["resumable"]),  # documents are recorded, in this or an earlier run
                    }
                )
            decision = interrupt({"kind": "resolve_select", "parked": listed})  # first: side effects follow (D6)
            if not isinstance(decision, dict):  # EOF or an unknown value: nothing is closed, nothing is resumed
                return {"resolve_mode": "done", "resolve_queue": [], "current": None, "last_decision": decision}
            finish = {str(k) for k in decision.get("finish", [])}
            names = {e["job_key"] for e in listed}
            closing = {str(k) for k in decision.get("close", [])} & names  # only an explicit close list (F4)
            for name in sorted(closing):
                resolver.close(name)
            queue = [e["job_key"] for e in listed if e["job_key"] in finish and e["resumable"]]
            return _load_resolve(state, queue)
        if state["last_decision"] == "missing_fact" and run.job is not None and run.pair is not None:
            hold = getattr(resolver, "hold", None)
            if hold is not None:
                hold(Parked(run.job, run.pair, tuple(run.missing)))  # the service looks the keys up in what it holds
            questions = resolver.questions([run.job.job_id])
            interrupt(
                {
                    "kind": "resolve_ask",
                    "questions": [
                        {
                            "id": sanitize_label(q["id"]),
                            "scope": sanitize_label(q["scope"]),
                            "label": sanitize_label(q["label"]),
                            "choices": [sanitize_label(c) for c in q["choices"]],
                        }
                        for q in questions
                    ],
                }
            )  # the driver saved the answers; resume carries ids only (D27)
            return {"last_decision": "answered", "resolve_rounds": state.get("resolve_rounds", 0) + 1}
        return _load_resolve(state, list(state["resolve_queue"]))

    def _load_resolve(state: RunState, queue: list[str]) -> dict[str, Any]:
        """Reopen the next queued parked posting with its recorded documents; no writer, no model call (D21)."""
        store = ports.outcomes
        assert store is not None
        records = {r.job_key: r for r in store.parked()}
        mismatched: ArtifactMismatch | None = None
        for name in queue:  # an earlier run's posting is rebuilt from its folder and recorded documents (P4-F5)
            record = records.get(name)
            if name not in run.kept and record is not None and record.resumable and ports.earlier is not None:
                try:
                    run.kept[name] = _earlier_kept(ports, session, name, record.documents)
                except ArtifactMismatch as exc:  # P4b-F8: this posting fails; the rest of the queue goes on
                    folder = hashlib.sha256(name.encode()).hexdigest()[:12]
                    store.record(ports.run_id, name, OutcomeRecord("failed", exc.code, None, run.stamp(), (), folder))
                    mismatched = exc
                    continue
                run.earlier[run.kept[name][0].key] = name
        queue = [name for name in queue if name in run.kept]
        if not queue and mismatched is not None:
            raise mismatched  # nothing left to resolve: stop with the error, the failed posting is already recorded
        if not queue:
            if ports.on_posting is not None:
                ports.on_posting(None, None)
            return {"resolve_mode": "done", "resolve_queue": [], "current": None, "last_decision": None}
        item, job, pair, files, revisions = run.kept[queue[0]]
        run.reset_posting()
        run.active, run.key, run.job, run.pair = item, item.key, job, pair
        if ports.on_posting is not None:
            ports.on_posting(job, pair)
        run.files, run.revisions, run.stopped = dict(files), dict(revisions), "after_form"
        refs = run.doc_refs(item.key)
        known = store.latest().get(item.identity)
        if known is not None and known.docs and list(known.docs) != refs:
            raise ArtifactMismatch(f"recorded documents differ from the kept ones for {item.key}")
        reason = known.reason if known is not None and known.reason else ""
        gate_parked = reason.startswith("DOCS:")
        return {
            "resolve_queue": queue,
            "resolve_mode": "ask_current",
            "current": item.key,
            "gate": "parked" if gate_parked else "passed",
            "hard_flags": [f for f in reason.removeprefix("DOCS:").split(",") if f] if gate_parked else [],
            "docs": {**state["docs"], item.key: refs},
            "cursor": None,
            "review_rounds": 0,
            "doc_revisions": 0,
            "resolve_rounds": 0,
            "last_decision": None,
        }

    def report(state: RunState) -> dict[str, Any]:
        return {"stopped": run.stopped}

    builder = StateGraph(RunState)
    builder.add_node("fetch_page", fetch_page)
    builder.add_node("score_posting", score_posting)
    builder.add_node("rank", rank_node)
    builder.add_node("tailor", tailor)
    builder.add_node("doc_review", doc_review)
    builder.add_node("form", form)
    builder.add_node("form_fill", form_fill)
    builder.add_node("captcha", captcha)
    builder.add_node("final_review", final_review)
    builder.add_node("submit", submit)
    builder.add_node("record", record)
    builder.add_node("resolve", resolve)
    builder.add_node("report", report)
    builder.add_edge(START, "fetch_page")
    builder.add_conditional_edges("fetch_page", route_after_fetch, ["score_posting", "report", "resolve"])
    builder.add_conditional_edges(
        "score_posting", route_after_score, ["score_posting", "fetch_page", "rank", "report"]
    )
    builder.add_edge("rank", "tailor")
    if ports.max_postings is None or ports.form_steps is not None:  # S44B: a bounded form run reviews and fills
        builder.add_conditional_edges("tailor", route_after_tailor, ["form", "doc_review", "record", "report"])
    else:
        builder.add_edge("tailor", "record")
    builder.add_conditional_edges("doc_review", route_after_doc_review, ["doc_review", "form_fill", "record"])
    builder.add_conditional_edges(
        "form_fill", route_after_form_fill, ["captcha", "final_review", "submit", "record", "resolve"]
    )
    builder.add_conditional_edges("resolve", route_after_resolve, ["doc_review", "form_fill", "report"])
    builder.add_conditional_edges("captcha", route_after_captcha, ["form_fill", "record"])
    builder.add_conditional_edges("final_review", route_after_final_review, ["submit", "form_fill", "record"])
    builder.add_edge("submit", "record")
    builder.add_conditional_edges("form", route_after_form, ["report", "record"])
    builder.add_conditional_edges("record", route_after_record, ["tailor", "fetch_page", "resolve", "report"])
    builder.add_edge("report", END)
    return builder.compile(checkpointer=checkpointer or InMemorySaver()), run


def _undecided(state: RunState) -> FormOutcome:
    """The posting's outcome when an interrupt ended it without a form result (cancel, EOF, caps, deadline)."""
    decision, cursor = state["last_decision"], state["cursor"]
    if decision in ("revise", "changes"):
        return FormOutcome("parked", ("REVIEW_LIMIT",))
    if cursor is not None and cursor["phase"] == "captcha" and decision in ("done", "timeout"):
        return FormOutcome("parked", ("CAPTCHA_TIMEOUT",))
    return FormOutcome("cancelled")


def _pending(graph: CompiledStateGraph[Any, Any, Any, Any], config: Any) -> Any:
    """The payload of the interrupt the graph is waiting on, or None when the run has ended."""
    for task in graph.get_state(config).tasks:
        if task.interrupts:
            return task.interrupts[0].value
    return None


def _drain(
    graph: CompiledStateGraph[Any, Any, Any, Any],
    config: Any,
    run_id: str,
    run: _Run,
    handler: InterruptHandler | None,
    abandoned: threading.Event,
    *,
    resuming: bool = False,
) -> None:
    """Stream the graph; each pending interrupt goes to the handler and its answer resumes the run (D9).

    A resumed run starts from its checkpoint (``None`` re-runs the pending node) instead of a fresh state.
    """
    work: Any = None if resuming else _initial_state(
        run_id,
        interactive=handler is not None and run.ports.form_steps is not None,
        max_postings=run.ports.run_max_postings,
        form_sites=run.ports.form_sites,
        no_submit=run.ports.no_submit,
    )
    if resuming and run.ports.no_submit:
        # Keep the tighter policy in the checkpoint if this run is interrupted again.
        work = Command(update={"no_submit": True})
    while True:
        for _ in graph.stream(work, config, stream_mode="values", durability="sync"):
            pass
        payload = _pending(graph, config)
        if payload is None:
            return
        if handler is None:  # nobody can answer: the run stays paused and its checkpoint is kept (F2)
            run.stopped, run.step = "paused", "form"
            return
        try:
            answer = handler(payload)
        except KeyboardInterrupt:  # Ctrl-C at a review: the checkpoint stays, the run can be resumed
            abandoned.set()
            run.stopped, run.step = "paused", "form"
            return
        if abandoned.is_set():  # the user interrupted the run: a late answer never resumes the graph
            return
        work = Command(resume=answer)


def _settle_if_open(
    loop: asyncio.AbstractEventLoop, settle: Callable[[BaseException | None], None], error: BaseException | None
) -> None:
    try:
        loop.call_soon_threadsafe(settle, error)
    except RuntimeError:  # the run was interrupted and its loop is gone: nobody is waiting
        pass


async def _in_daemon_thread(work: Callable[[], None]) -> None:
    """Run a blocking graph segment in a daemon thread and await it (R1: sync graph, SqliteSaver-compatible)."""
    loop = asyncio.get_running_loop()
    done: asyncio.Future[None] = loop.create_future()

    def settle(error: BaseException | None) -> None:
        if done.cancelled():
            return
        if error is None:
            done.set_result(None)
        else:
            done.set_exception(error)

    def target() -> None:
        try:
            work()
        except BaseException as exc:  # handed to the awaiting facade, which decides what to do
            _settle_if_open(loop, settle, exc)
        else:
            _settle_if_open(loop, settle, None)

    threading.Thread(target=target, daemon=True, name="run-graph").start()
    while not done.done():  # wake regularly so a Ctrl-C delivered to the main thread is seen at once
        await asyncio.wait({done}, timeout=_POLL_SECONDS)
    await done


_POLL_SECONDS = 0.1


KEEP_THREADS = 20  # unfinished run threads kept in the checkpoint file; the oldest are pruned at the start (D10)
_RESTART_NODES = frozenset({"captcha", "final_review", "submit"})  # nodes that need the live page


def open_sqlite_checkpointer(path: Path) -> SqliteSaver:
    """The run-state checkpointer (R3): the file is created 0600 before SQLite opens it; no WAL sidecar surprises."""
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    os.close(descriptor)
    os.chmod(path, 0o600)
    connection = sqlite3.connect(path, check_same_thread=False)
    connection.execute("PRAGMA busy_timeout = 5000")
    return SqliteSaver(connection)


def _threads(checkpointer: BaseCheckpointSaver[Any], limit: int | None) -> list[str]:
    """Run ids with a stored checkpoint, newest first (``limit`` counts checkpoints; None reads them all)."""
    found: list[str] = []
    for item in checkpointer.list(None, limit=limit):
        thread = str(item.config["configurable"]["thread_id"])
        if thread not in found:
            found.append(thread)
    return found


def latest_unfinished(checkpointer: BaseCheckpointSaver[Any], *, limit: int = 50) -> str | None:
    """The newest run with a stored checkpoint: clean finishes delete theirs, so what is left is unfinished."""
    threads = _threads(checkpointer, limit)
    return threads[0] if threads else None


def _prune(checkpointer: BaseCheckpointSaver[Any]) -> None:
    for thread in _threads(checkpointer, None)[KEEP_THREADS:]:  # by distinct thread, however many checkpoints each has
        checkpointer.delete_thread(thread)


def _search_stats(ports: PipelinePorts) -> SearchStats:
    """The search port's counts (45a); an empty count when the run has no such port."""
    return ports.search_stats() if ports.search_stats is not None else SearchStats()


def _refused(ports: PipelinePorts, stopped: Stopped, code: str, text: str) -> RunReport:
    """A report for a run that never started (locked, nothing to resume, incompatible checkpoint)."""
    ports.close()
    return RunReport(
        run_id=ports.run_id, last_step="search", stopped=stopped, error=code, next_step=f"{code}: {text}",
        search=_search_stats(ports),
    )


def _rehydrate(run: _Run, state: Mapping[str, Any]) -> None:
    """Restart: an empty scratch is reloaded from stored files by sha256 ref (D5); the form page is reopened (D8)."""
    ports, session = run.ports, run.session
    run.begin()
    if ports.on_posting is not None:
        ports.on_posting(None, None)  # a restart holds no posting until one is loaded below
    run.batches.resume_at(state["page_offset"], state["requests_used"])
    run.calls = state["calls"]
    _restore_outcomes(run, state)
    ref = state["batch_ref"]
    if ports.read is None or ref is None:
        return
    run.page = tuple(_model(ProviderPosting, item) for item in _load_json(ports, "", ref))
    current, keys = state["current"], state["batch"]
    scored: list[Scored] = []
    for key in dict.fromkeys([*state["ranked"], *([current] if current else [])]):
        scratch = session.scratch(key)
        if scratch is None and key in keys:
            files = state["postings"].get(key, {}).get("artifacts", {})
            if not {"jd.json", "job.json", "match.json"} <= files.keys():
                continue
            jd = _load_json(ports, key, files["jd.json"])["text"]
            model = _model(JobModel, _load_json(ports, key, files["job.json"]))
            match = _model(MatchResult, _load_json(ports, key, files["match.json"]))
            index = keys.index(key)
            scratch = PostingScratch(index, run.page[index], state["postings"][key]["identity"], jd, model, match)
            session.keep(key, scratch)
        if scratch is not None:
            scored.append(
                Scored(scratch.index, scratch.posting, scratch.identity, key, scratch.jd, scratch.model, scratch.match)
            )
    if current is not None:
        run.ranked = scored
    item = next((s for s in scored if s.key == current), None)
    refs = state["docs"].get(current) if current else None
    queue = state["resolve_queue"]
    if item is None and current is not None and state["resolve_mode"] == "ask_current" and queue:
        if hashlib.sha256(queue[0].encode()).hexdigest()[:12] == current:  # an earlier run's posting (F1, D21)
            _rehydrate_earlier(run, state, queue[0])
            return
    if item is None or not refs:
        return  # nothing was tailored yet: the pending node does it
    run.active, run.key = item, item.key
    run.job = tailoring_job(item.posting, item.jd, item.model)
    run.pair = ports.stored_pair(run.job.job_id) if ports.stored_pair is not None else None
    _check_pair(run.pair, refs)  # F3: the stored pair is the one this run recorded, not another run's revision
    if ports.on_posting is not None:
        ports.on_posting(run.job, run.pair)
    for doc in refs:
        name = doc["relpath"].split("/", 1)[1]
        raw = ports.read(item.key, name)
        if raw is None or hashlib.sha256(raw).hexdigest() != doc["sha256"]:
            raise ArtifactMismatch(f"document sha256 differs from its recorded ref for {doc['relpath']}")
        run.files[name] = raw
        run.revisions[doc["kind"]] = doc["revision"]
        run.documents.append(doc["relpath"])
    run.parked = state["gate"] == "parked"
    run.step, run.stopped = "tailored", "after_tailoring"
    cursor = state["cursor"]
    if cursor is not None and session.page(item.key) is not None:  # same process: the page is still open
        run.cursor = FormCursor(
            run.job.job_id,
            cursor["page_index"],
            tuple(cursor["filled_pages"]),
            cursor["phase"],
            cursor["captcha_deadline"],
        )


def _restore_outcomes(run: _Run, state: Mapping[str, Any]) -> None:
    """The postings settled before the interruption stay in the resumed run's report and counts."""
    for row in state.get("outcomes", []):
        key, status, reasons = row["job_key"], row["outcome"], row["reasons"]
        run.outcomes.append(
            PostingOutcome(
                key=key, last_step=row["step"], status=status,
                reason=(reasons[0] if reasons else "parked") if status == "parked" else None,
            )
        )
        run.handled.add(key)
        run.count(status)
        run.sites[key], run.landed[key] = row.get("form_site", ""), row.get("form_site_landed", "")
        run.documents.extend(doc["relpath"] for doc in state["docs"].get(key, []))


def _check_pair(pair: DocumentPair | None, docs: Sequence[DocRef]) -> None:
    """The pair shown and filled must be the texts this run recorded (resume.txt, letter.txt sha256): fail-closed."""
    if pair is None:
        return
    texts = {"resume.txt": pair.resume.text, "letter.txt": pair.letter.text}
    for doc in docs:
        name = doc["relpath"].split("/", 1)[-1]
        if name in texts and hashlib.sha256(texts[name].encode("utf-8")).hexdigest() != doc["sha256"]:
            raise ArtifactMismatch(f"stored document pair differs from the recorded ref for {doc['relpath']}")


def _rehydrate_earlier(run: _Run, state: Mapping[str, Any], identity: str) -> None:
    """Restart while an earlier run's parked posting is resolved: rebuild it from its folder (sha256-checked, F1)."""
    ports = run.ports
    store, key = ports.outcomes, hashlib.sha256(identity.encode()).hexdigest()[:12]
    try:
        record = next((r for r in store.parked() if r.job_key == identity), None) if store is not None else None
        if record is None or not record.resumable or ports.earlier is None:
            raise ArtifactMismatch(f"the parked posting to resolve is no longer recorded: {key}")
        kept = _earlier_kept(ports, run.session, identity, record.documents)
    except ArtifactMismatch as exc:  # the thread ends: nothing is shown, filled or clicked
        if store is not None:
            store.record(ports.run_id, identity, OutcomeRecord("failed", exc.code, None, run.stamp(), (), key))
        raise
    item, job, pair, files, revisions = kept
    run.kept[identity] = kept
    run.earlier[item.key] = identity
    run.active, run.key, run.job, run.pair = item, item.key, job, pair
    if ports.on_posting is not None:
        ports.on_posting(job, pair)
    run.files, run.revisions = dict(files), dict(revisions)
    run.documents.extend(doc["relpath"] for doc in record.documents)
    run.parked = state["gate"] == "parked"
    run.step, run.stopped = "tailored", "after_form"


_EARLIER_BATCHES = 50  # batch-<n>.json files looked at in an earlier run folder (n is the request count)


def _earlier_kept(
    ports: PipelinePorts, session: RunSession, identity: str, docs: Sequence[DocRef]
) -> tuple[Scored, Job, DocumentPair | None, dict[str, str | bytes], dict[str, int]]:
    """Rebuild a parked posting of an earlier run from its stored run folder and recorded documents (P4-F5, D21).

    Every recorded document is verified by its sha256; a missing or changed file is refused (fail-closed).
    """
    reader, key = ports.earlier, hashlib.sha256(identity.encode()).hexdigest()[:12]
    assert reader is not None

    def need(relpath: str) -> bytes:
        raw = reader(identity, relpath)
        if raw is None:
            raise ArtifactMismatch(f"artifact missing: {relpath}")
        return raw

    files: dict[str, str | bytes] = {}
    revisions: dict[str, int] = {}
    for doc in docs:
        raw = need(doc["relpath"])
        if hashlib.sha256(raw).hexdigest() != doc["sha256"]:
            raise ArtifactMismatch(f"document sha256 differs from its recorded ref for {doc['relpath']}")
        files[doc["relpath"].split("/", 1)[1]] = raw
        revisions[doc["kind"]] = doc["revision"]
    jd = json.loads(need(f"{key}/jd.json"))["text"]
    model = _model(JobModel, json.loads(need(f"{key}/job.json")))
    match = _model(MatchResult, json.loads(need(f"{key}/match.json")))
    found: tuple[int, ProviderPosting] | None = None
    for number in range(1, _EARLIER_BATCHES + 1):
        stored = reader(identity, f"batch-{number}.json")
        if stored is None:
            continue
        page = [_model(ProviderPosting, item) for item in json.loads(stored)]
        found = next(((i, p) for i, p in enumerate(page) if posting_key(p) == identity), None)
        if found is not None:
            break
    if found is None:
        raise ArtifactMismatch(f"posting missing from the stored pages of its run: {key}")
    index, posting = found
    job = tailoring_job(posting, jd, model)
    pair = ports.stored_pair(job.job_id) if ports.stored_pair is not None else None
    if pair is None:
        raise ArtifactMismatch(f"recorded document pair missing for {key}")
    _check_pair(pair, docs)  # F3: another run's newer revision is never shown or filled
    session.keep(key, PostingScratch(index, posting, identity, jd, model, match))  # the driver confirms identity by it
    return Scored(index, posting, identity, key, jd, model, match), job, pair, files, revisions


def _park_reason(exc: BaseException, node: ParkNode, run: _Run, ports: PipelinePorts) -> str | None:
    """``<step>:<code>`` when a bounded run parks this one posting and goes on; ``None`` keeps the run-ending path.

    Unbounded runs and a reserved submit never continue. Provider auth, rate-limit and connection failures are plain
    ``LLMError`` (never ``LLMTimeout``/``LLMSchemaError``), so they still stop the run.
    """
    if ports.max_postings is None or run.reserved:
        return None
    if node in ("score_posting", "tailor") and isinstance(exc, (LLMTimeout, LLMSchemaError)):
        step = "extract" if node == "score_posting" else "tailor"
        return f"{step}:{'timeout' if isinstance(exc, LLMTimeout) else 'schema_invalid'}"
    if node == "tailor" and type(exc) is ValueError:
        return _PDF_PARKS.get(str(exc))
    if node == "form_fill" and isinstance(exc, PageError):
        return _FORM_PARKS.get(exc.code)
    return None


def _report_failure(ports: PipelinePorts, run: _Run, exc: BaseException, key: str | None = None) -> None:
    """Hand a run-stopping failure and the posting in progress to ``on_failure``; never changes the outcome.
    ``key`` names a posting being scored, which has no active (tailored) posting yet."""
    if ports.on_failure is None:
        return
    with contextlib.suppress(Exception):
        item = run.active
        facts = item.posting.facts if item is not None else None
        ports.on_failure(
            exc, run.step, item.key if item is not None else key,
            facts.company if facts is not None else None, facts.title if facts is not None else None,
        )  # fmt: skip


async def _execute(
    ports: PipelinePorts, graph: CompiledStateGraph[Any, Any, Any, Any], run: _Run, config: Any, *, resuming: bool
) -> RunReport:
    """Drive the graph on a daemon thread and turn its end, Ctrl-C or typed error into the report."""
    run.loop = asyncio.get_running_loop()
    abandoned = threading.Event()
    clean = False
    try:
        await _in_daemon_thread(
            lambda: _drain(graph, config, ports.run_id, run, ports.interrupts, abandoned, resuming=resuming)
        )
        clean = run.stopped != "paused"
    except (asyncio.CancelledError, KeyboardInterrupt):  # a real Ctrl-C reaches the main thread, not the prompt's
        abandoned.set()
        run.stopped, run.step = "paused", "form"
        task = asyncio.current_task()
        if task is not None:
            while task.cancelling():
                task.uncancel()
    except GraphRecursionError as exc:  # the graph ran past its step budget (typed error, F7)
        _report_failure(ports, run, exc)
        run.stopped, run.error = "error", "run:graph_limit"
        run.fail(exc)
    except (DomainError, ValueError, OSError, PageError) as exc:  # stop; the posting stays unrecorded. Bugs propagate.
        _report_failure(ports, run, exc)  # before fail(), which clears the active posting
        run.stopped, run.error = "error", error_text(exc)
        if isinstance(exc, LLMUnavailable):
            run.error, run.next_step = MODEL_UNAVAILABLE, NEXT_STEPS["model_unavailable"]
        run.fail(exc)  # D13: the tailored posting in progress is recorded failed; the report keeps every outcome
    except Exception as exc:  # an unexpected bug: recorded for the run diary, then re-raised unchanged
        _report_failure(ports, run, exc)
        raise
    finally:
        if clean and ports.checkpointer is not None:  # a clean finish leaves nothing to resume (D10)
            with contextlib.suppress(sqlite3.Error, OSError):
                ports.checkpointer.delete_thread(ports.run_id)  # type: ignore[attr-defined]
        ports.close()
        if ports.session is None:
            run.session.close()
    if run.stopped == "paused" and ports.checkpointer is None:
        run.next_step = "Session closed without a saved checkpoint. Start again to continue."
    report = run.report(run.batches.requests)
    ports.write("", "report.json", report.model_dump(mode="json"))
    return report


_RESOLVE_STEPS = 24  # load, review revisions, three question rounds, each with a refill, and the record


def _step_limit(ports: PipelinePorts, max_requests: int) -> int:
    # The public board provider scores its entire bounded pool in a single request.
    if ports.query.greenhouse_board:
        limit = recursion_limit(1, ports.run_max_postings, batch_size=GREENHOUSE_CANDIDATE_LIMIT)
    else:
        limit = recursion_limit(max_requests, ports.run_max_postings, batch_size=PAGE_SIZE)
    if ports.resolver is None or ports.outcomes is None:
        return limit
    # every parked posting can be resolved in this run: earlier ones and those this run may park
    return limit + _RESOLVE_STEPS * (len(ports.outcomes.parked()) + ports.run_max_postings)


async def run_graph_pipeline(ports: PipelinePorts, *, max_requests: int, backoff: float) -> RunReport:
    """One bounded batch through the compiled graph; the report is built from the run's own progress."""
    if ports.cache is not None and not ports.prompt_version:
        raise ValueError("a job model cache needs a prompt_version")
    lease = ports.run_lock.try_acquire() if ports.run_lock is not None else None
    if ports.run_lock is not None and lease is None:  # R8: one run or resume at a time (A11)
        return _refused(ports, "error", "run:locked", "another run or resume is active; wait for it to finish.")
    try:
        if ports.checkpointer is not None:
            _prune(ports.checkpointer)  # type: ignore[arg-type]
        graph, run = _compile(ports, max_requests, backoff, ports.checkpointer)  # type: ignore[arg-type]
        config: Any = {
            "configurable": {"thread_id": ports.run_id},
            "recursion_limit": _step_limit(ports, max_requests),
        }
        return await _execute(ports, graph, run, config, resuming=False)
    finally:
        if lease is not None:
            lease.release()


async def resume_graph_pipeline(
    ports: PipelinePorts, *, run_id: str | None, max_requests: int = 3, backoff: float = 0.0
) -> RunReport:
    """Continue an unfinished run from its checkpoint; the pending node runs again with the recorded documents."""
    lease = ports.run_lock.try_acquire() if ports.run_lock is not None else None
    if ports.run_lock is not None and lease is None:
        return _refused(ports, "error", "run:locked", "another run or resume is active; wait for it to finish.")
    try:
        saver: Any = ports.checkpointer
        target = None if saver is None else (run_id or latest_unfinished(saver))
        if saver is None or target is None:
            return _refused(ports, "no_postings", "run:no_unfinished", "there is no unfinished run to resume.")
        ports = replace(ports, run_id=target)
        graph, run = _compile(ports, max_requests, backoff, saver)
        config: Any = {
            "configurable": {"thread_id": target},
            "recursion_limit": _step_limit(ports, max_requests),
        }
        snapshot = graph.get_state(config)
        if not snapshot.values:
            return _refused(ports, "no_postings", "run:no_unfinished", "there is no unfinished run to resume.")
        if snapshot.values.get("graph_version") != GRAPH_VERSION:  # fail-closed: the topology changed (D12)
            return _refused(
                ports, "no_postings", "run:resume_incompatible", "the run was saved by another version; run again."
            )
        if (
            ports.outcomes is not None
            and "resolve" in snapshot.next
            and snapshot.values.get("resolve_mode") == "select"
            and snapshot.values.get("current") is None
            and not ports.outcomes.parked()
        ):
            # the run waits at resolve_select but no parked posting is left (the queued one is recorded
            # failed/artifact_mismatch): nothing is filled or clicked; the stale thread ends (P4b-F8)
            with contextlib.suppress(sqlite3.Error, OSError):
                saver.delete_thread(target)
            ports.close()
            return RunReport(
                run_id=target, last_step="search", stopped="no_postings", next_step=NEXT_STEPS["no_postings"],
                search=_search_stats(ports),
            )
        try:
            _rehydrate(run, snapshot.values)
        except (DomainError, ValueError, OSError) as exc:
            run.fail(exc)  # P4b-F8: the posting being restored is recorded failed (artifact_mismatch), not retried
            if isinstance(exc, ArtifactMismatch):
                with contextlib.suppress(sqlite3.Error, OSError):
                    saver.delete_thread(target)  # the thread ends: a later --resume does not error on it again
            ports.close()
            return RunReport(
                run_id=target, last_step="search", stopped="error", error=error_text(exc),
                next_step=NEXT_STEPS["error"], search=_search_stats(ports),
            )  # fmt: skip
        current = snapshot.values["current"]
        if current is not None and set(snapshot.next) & _RESTART_NODES and run.session.page(current) is None:
            # D8: the live page is gone after a restart: reset the cursor and go back through the form fill
            graph.update_state(config, {"cursor": None, "last_decision": "approve"}, as_node="doc_review")
        return await _execute(ports, graph, run, config, resuming=True)
    finally:
        if lease is not None:
            lease.release()
