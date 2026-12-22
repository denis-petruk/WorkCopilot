"""What one run knows outside its checkpoint, and the helpers its nodes share.

Graph state carries keys and counters only. Postings, documents and page objects live here for this process;
what a restart needs is read back from stored files and checked by sha256.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, TypeVar

from job_automation.forms.application.service import FormCursor
from job_automation.forms.ports import PageError
from job_automation.jobs.application.pipeline import (
    NEXT_STEPS,
    Batches,
    FormOutcome,
    OutcomeStatus,
    PipelinePorts,
    PostingOutcome,
    Scored,
    Step,
    Stopped,
    TailoredPosting,
)
from job_automation.jobs.domain.models import Job, ProviderPosting
from job_automation.jobs.domain.policies import place_of, posting_print
from job_automation.jobs.ports import PostingScratch, RunSession
from job_automation.orchestration.run_edges import (
    DocRef,
    LoopStop,
    OutcomeRecord,
    PostingState,
    RunState,
)
from job_automation.shared.errors import CandidateNotReadyError, DomainError
from job_automation.shared.llm import LLMSchemaError, LLMTimeout, LLMUnavailable

if TYPE_CHECKING:
    from job_automation.forms.ports import PagePort
    from job_automation.tailoring.domain.documents import DocumentPair

from job_automation.orchestration.run_artifacts import ArtifactMismatch

T = TypeVar("T")
_T = TypeVar("_T")


MODEL_UNAVAILABLE = "run:model_unavailable"  # rate limit or outage that outlasted the retries
CAPTCHA_SECONDS = 900  # how long a CAPTCHA may stay unsolved before the posting parks (security.md)
MAX_ROUNDS = 3  # question rounds per resolved posting
MAX_RETRIES = 3  # failed attempts of one posting before it parks RETRY_LIMIT
ParkNode = Literal["score_posting", "tailor", "form_fill"]
# Per-posting failures a bounded run parks before it goes on to the next posting (closed list, deny by default).
_PDF_PARKS: dict[str, str] = {
    "run:pdf_failed:charset": "tailor:pdf_charset",
    "run:pdf_failed:too_long": "tailor:pdf_too_long",
    "run:pdf_failed:empty": "tailor:pdf_empty",
}
_FORM_PARKS: dict[str, str] = {"option_not_found": "form:option_not_found", "field_missing": "form:field_missing"}
STEP_PARKS: frozenset[str] = frozenset({
    "extract:timeout", "extract:schema_invalid", "tailor:timeout", "tailor:schema_invalid",
    *_PDF_PARKS.values(), *_FORM_PARKS.values(),
})


class NoRunLoop(DomainError):
    """A port was called before the facade attached its event loop (fail-closed)."""

    code = "run_loop_missing"


def utc_in(seconds: int) -> str:
    return (datetime.now(UTC) + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def doc_kind(name: str) -> str | None:
    stem = name.lower()
    if stem.startswith("resume"):
        return "resume"
    if stem.startswith("letter"):
        return "letter"
    return "writer_raw" if "writer_raw" in stem else None


def folder_key(identity: str) -> str:
    """The short hashed name a posting's files are stored under."""
    return hashlib.sha256(identity.encode()).hexdigest()[:12]


def bounded_key(posting: ProviderPosting) -> str:
    # Different board IDs can share an employer URL; retain each admitted ordinal's own evidence key.
    source = posting.alias.source
    return folder_key(f"{source.provider}:{source.provider_job_id}")


class ScratchSession:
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
class RunContext:
    """Run-scoped progress that the report is built from, also after a failure (never in graph state)."""

    ports: PipelinePorts
    batches: Batches
    session: RunSession
    max_requests: int
    outcomes: list[PostingOutcome] = field(default_factory=list)
    documents: list[str] = field(default_factory=list)
    batch_seen: set[str] = field(default_factory=set)
    calls: int = 0
    base_calls: int = 0  # dispatched model calls when this process started (the report shows the difference)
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
    active: Scored | None = None  # the ranked posting being tailored and applied now
    handled: set[str] = field(default_factory=set)  # keys of tailored postings that were settled
    skipped_form: str | None = None  # `form:<status>:<code>` when the form step skipped or blocked the posting
    applied_elsewhere: bool = False  # the outcome store says another run already applied
    # parked postings of this process by identity: what resolve reopens (documents are the recorded ones)
    kept: dict[str, tuple[Scored, Job, DocumentPair | None, dict[str, str | bytes], dict[str, int]]] = field(
        default_factory=dict
    )
    missing: list[str] = field(default_factory=list)  # labels the form revealed while resolving
    earlier: dict[str, str] = field(default_factory=dict)  # posting key -> identity (rebuilt from an earlier run)
    reserved: bool = False  # the form was handed to the owner: nothing may retry this posting
    sites: dict[str, str] = field(default_factory=dict)  # posting key -> FormSite.label() at screening
    site_kinds: dict[str, str] = field(default_factory=dict)  # posting key -> FormSite.kind (trace enum only)
    landed: dict[str, str] = field(default_factory=dict)  # posting key -> label of the opened form page
    tally: dict[str, int] = field(default_factory=dict)  # outcome status -> count of tailored postings
    duplicate_keys: set[str] = field(default_factory=set)  # keys of screened repeats (report only)
    duplicates: int = 0  # duplicate occurrences, including repeated hits for the same key
    screened_keys: set[str] = field(default_factory=set)  # report identities seen during this run
    trace_dropped: int = 0
    screened: int = 0
    eligible: int = 0
    site_filtered: int = 0
    loop_stop: LoopStop | Literal[""] = ""  # why the ranked loop ended

    def activate(self, item: Scored, job: Job, pair: DocumentPair | None) -> None:
        """Make this posting the active one and tell the caller which documents belong to it."""
        self.active, self.key, self.job, self.pair = item, item.key, job, pair
        if self.ports.on_posting is not None:
            self.ports.on_posting(job, pair)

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
        """The tailored posting's outcome and reasons."""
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
        facts = item.posting.facts
        store.record(
            self.ports.run_id,
            item.identity,
            OutcomeRecord(
                status, ",".join(reasons) or None, detail, self.stamp(), tuple(self.doc_refs(item.key)), item.key,
                seen_as=posting_print(facts.company, facts.title, place_of(facts), item.jd),
                url=item.posting.apply_url or item.posting.alias.url,
            ),
        )

    def fail(self, exc: BaseException) -> None:
        """A typed error while a tailored posting was in progress: record it failed, or parked after the cap."""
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
        if self.reserved:  # handed to the owner, who may have clicked: never retry
            status, reasons = "parked", ("SUBMIT_UNCONFIRMED",)
        elif known is not None and known.retries >= MAX_RETRIES:
            status, reasons = "parked", ("RETRY_LIMIT",)
        else:
            status, reasons = "failed", (code,)
        self.persist(item, status, reasons)  # type: ignore[arg-type]
        self.count(status)
        detail = exc.step if isinstance(exc, PageError) else code  # reason = code, detail = step
        self.settle(status, detail=detail)  # type: ignore[arg-type]
        self.active = None

    def already_applied(self) -> bool:
        """Re-read the store before the form acts: a posting applied meanwhile is skipped."""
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
            if revised and (kind := doc_kind(name)) is not None:
                self.revisions[kind] = self.revisions.get(kind, 1) + 1
        if tailored.pair is not None:
            self.pair = tailored.pair

    def doc_refs(self, key: str) -> list[DocRef]:
        refs: list[DocRef] = []
        for name, data in self.files.items():
            if (kind := doc_kind(name)) is None:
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
        that holds the verified bytes; a changed or missing file is refused (fail-closed)."""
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
        """Run an async port on the facade's loop from a graph (sync) node thread and wait for it."""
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
        """Ranked postings no tailoring reached: reported, never persisted."""
        if not self.handled or self.ports.max_postings is not None:
            return []
        status: OutcomeStatus | None = "outranked" if self.ports.outcomes is not None else None
        return [
            PostingOutcome(key=r.key, last_step="match", reason="outranked", coverage=r.match.coverage, status=status)
            for r in self.ranked
            if r.key not in self.handled
        ]


def resolve_opens(run: RunContext, state: RunState) -> bool:
    """The resolve phase opens once the ranked loop is over: an interactive run with something parked."""
    store = run.ports.outcomes
    return (
        state["last_decision"] != "eof"
        and run.ports.resolver is not None
        and store is not None
        and state.get("interactive", False)
        and bool(store.parked())
    )


def posting_state(key: str, identity: str, employer: str, route: str) -> PostingState:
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


def park_reason(exc: BaseException, node: ParkNode, run: RunContext, ports: PipelinePorts) -> str | None:
    """``<step>:<code>`` when a bounded run parks this one posting and goes on; ``None`` keeps the run-ending path.

    Unbounded runs and a handed-over form never continue. Provider auth, rate-limit and connection failures are plain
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


def report_failure(ports: PipelinePorts, run: RunContext, exc: BaseException, key: str | None = None) -> None:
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
