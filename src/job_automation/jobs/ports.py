"""Job search application contracts and ports."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Annotated, Final, Literal, Protocol, Self

from pydantic import Field, model_validator

from job_automation.jobs.domain.models import (
    DomainModel,
    Eligibility,
    Job,
    JobChunks,
    JobFingerprint,
    JobModel,
    JobPreferences,
    JobPreferencesPayload,
    JobSourceKey,
    MatchResult,
    ProviderPosting,
    Route,
    Score,
)
from job_automation.shared.errors import DomainError

if TYPE_CHECKING:
    from job_automation.forms.application.service import (
        ApplyResult,
        FillStep,
        FormCursor,
        SubmitStep,
    )
    from job_automation.forms.ports import PagePort
    from job_automation.orchestration.run_edges import (
        InterruptPayload,
        OutcomeRecord,
        ParkedItem,
        ParkedRecord,
        QuestionItem,
        ResumeValue,
        SeenRecord,
    )
    from job_automation.tailoring.application.service import Decision, Delivery
    from job_automation.tailoring.domain.documents import DocumentPair

__all__ = ["Eligibility", "JobChunks", "Route", "Score"]  # value types owned by the domain, re-exported

RunPhase = Literal[
    "queueing",
    "preparing",
    "interrupted_queueing",
    "interrupted_preparing",
    "complete",
    "partial",
]



UnresolvedReason = Literal[
    "needs_human",
    "missing_description",
    "incomplete_description",
    "description_too_large_for_model",
    "incomplete_requirements",
    "invalid_requirements",
    "extraction_invalid",
    "model_unavailable",
    "model_timeout",
    "job_changed",
    "no_scorable_qualifications",
]


class ReviewCancelled(DomainError):
    """The user ended a review without an answer (end of input); nothing is submitted."""

    def __init__(self) -> None:
        super().__init__("review:cancelled")


class JobPreferencesNotFound(DomainError):
    """The requested profile does not exist."""


class SearchResumeUnavailable(DomainError):
    """The requested run cannot resume."""


class SearchBusy(DomainError):
    """Another job search is active."""


class JobSearchResultEntry(DomainModel):
    run_id: str
    preferences_id: str
    preferences_revision: int = Field(gt=0)
    job_id: str
    job_revision: int = Field(gt=0)
    queue_position: int = Field(gt=0)
    extraction_status: Literal["pending", "ready", "unresolved"]
    reason: UnresolvedReason | None = None
    # Derived from cached requirements on read; never persisted.
    route: Route | None = None
    score: float | None = None
    gaps: tuple[str, ...] = ()
    eligibility: Eligibility | None = None
    cache: Literal["hit", "fresh"] | None = None

    @model_validator(mode="after")
    def validate_outcome(self) -> Self:
        if (self.extraction_status == "unresolved") != (self.reason is not None):
            raise ValueError("invalid_result_state")
        return self


class JobSearchRun(DomainModel):
    run_id: str
    preferences_id: str
    preferences_revision: int = Field(gt=0)
    revision: int = Field(gt=0)
    phase: RunPhase
    preparation_contract: str
    coverage_json: str
    expected_queue_count: int = Field(ge=0)


CATALOG_BOARDS: Final = "*"
"""Board value meaning "every active board of the shipped catalog"; a comma list stays a 1-5 slug debug list."""

GreenhouseBoards = Annotated[
    str, Field(pattern=r"^(\*|[A-Za-z0-9_-]{1,100}(,[A-Za-z0-9_-]{1,100}){0,4})$")
]


PROFILE_TITLE = "@profile"  # ``SearchQuery.title``: match the profile's search plan instead of one phrase


class SearchQuery(DomainModel):
    query_ordinal: int = Field(ge=0)
    title: str
    country_code: str
    region: str | None = None
    city: str | None = None
    work_mode: Literal["onsite", "hybrid", "remote"]
    providers: tuple[Literal["indeed", "linkedin", "greenhouse"], ...]
    offset: int = Field(0, ge=0)
    greenhouse_board: GreenhouseBoards | None = None

    @model_validator(mode="after")
    def validate_board(self) -> Self:
        if self.greenhouse_board is not None or "greenhouse" in self.providers:
            if self.providers != ("greenhouse",) or not self.greenhouse_board:
                raise ValueError("invalid_greenhouse_board")
        return self


CoverageStatus = Literal[
    "exhausted_supported_search",
    "timeout",
    "rate_limited",
    "needs_human",
    "unavailable",
    "bad_response",
    "coverage_unknown",
]


class LookupCoverage(DomainModel):
    query_ordinal: int = Field(ge=0)
    provider: Literal["indeed", "linkedin", "greenhouse"]
    status: CoverageStatus


class BoardListing(DomainModel):
    """One board's listing outcome in a run; ``http_status`` 404 disables the board."""

    slug: str
    status: CoverageStatus
    http_status: int | None
    jobs: int = Field(0, ge=0)


class SearchStats(DomainModel):
    boards_listed: int = Field(0, ge=0)
    boards_failed: int = Field(0, ge=0)
    descriptions_fetched: int = Field(0, ge=0)


class BoardCatalogPort(Protocol):
    def seed(self, slugs: Sequence[str]) -> int: ...

    def active(self) -> tuple[str, ...]: ...

    def record(self, listings: Sequence[BoardListing], at: datetime) -> None: ...


class BoardSearchResult(DomainModel):
    postings: tuple[ProviderPosting, ...]
    coverage: tuple[LookupCoverage, ...]
    matched: int = 0  # postings that passed location and title, before handled ones were removed


class JobSearchPort(Protocol):
    async def search(self, query: SearchQuery) -> BoardSearchResult: ...


class RunJobSearch(DomainModel):
    status: Literal["complete", "partial", "failed", "interrupted"]
    run_id: str | None = None
    preferences_id: str
    preferences_revision: int = Field(gt=0)
    coverage: tuple[LookupCoverage, ...] = ()
    ready_count: int = Field(default=0, ge=0)
    pending_count: int = Field(default=0, ge=0)
    unresolved_count: int = Field(default=0, ge=0)
    filtered_count: int = Field(default=0, ge=0)
    terminal_excluded_count: int = Field(default=0, ge=0)
    identity_held_count: int = Field(default=0, ge=0)


class ListJobResults(DomainModel):
    preferences_id: str
    preferences_revision: int = Field(gt=0)
    run_id: str | None = None
    phase: RunPhase | None = None
    coverage: tuple[LookupCoverage, ...] = ()
    ready: tuple[JobSearchResultEntry, ...] = ()
    pending: tuple[JobSearchResultEntry, ...] = ()
    unresolved: tuple[JobSearchResultEntry, ...] = ()
    prepared: tuple[Job, ...] = ()


class LeaseHandle(Protocol):
    def release(self) -> None: ...


class EmployerTextPort(Protocol):
    async def fetch_text(self, url: str) -> str | None: ...


class SearchLeasePort(Protocol):
    async def acquire(self, timeout_s: float) -> LeaseHandle | None: ...


class JobPreferencesRepository(Protocol):
    def create_preferences(self, preferences: JobPreferences) -> JobPreferences: ...
    def replace_preferences(
        self, preferences_id: str, expected_revision: int, payload: JobPreferencesPayload
    ) -> JobPreferences: ...
    def get_preferences(self, preferences_id: str) -> JobPreferences: ...
    def list_preferences(self, candidate_id: str) -> tuple[JobPreferences, ...]: ...


class JobRepositoryPort(JobPreferencesRepository, Protocol):
    def active_candidate_id(self) -> str | None: ...
    def identity_candidates(
        self, sources: tuple[JobSourceKey, ...], fingerprints: tuple[JobFingerprint, ...]
    ) -> tuple[Job, ...]: ...
    def current_run(self, preferences_id: str) -> JobSearchRun | None: ...
    def begin_run(self, run: JobSearchRun, first_chunk: tuple[QueuedJob, ...]) -> None: ...
    def append_chunk(self, run: JobSearchRun, chunk: tuple[QueuedJob, ...]) -> None: ...
    def set_phase(self, run: JobSearchRun, phase: RunPhase) -> None: ...
    def resume_run(
        self, preferences_id: str, expected_revision: int, run_id: str, preparation_contract: str
    ) -> JobSearchRun: ...
    def list_entries(self, run: JobSearchRun) -> tuple[JobSearchResultEntry, ...]: ...
    def read_pending(self, run: JobSearchRun, job_id: str) -> Job: ...
    def read_ready(self, run: JobSearchRun, job_id: str) -> Job: ...
    def save_outcome(self, run: JobSearchRun, job: Job, entry: JobSearchResultEntry) -> None: ...
    def cleanup_orphaned(self, limit: int = 32) -> int: ...
    def cleanup_superseded(self, limit: int = 32) -> int: ...


class QueuedJob(DomainModel):
    job: Job
    entry: JobSearchResultEntry


class PageRead(DomainModel):
    status: int | None
    final_url: str
    challenge: bool = False
    password_field: bool = False
    blocks: tuple[str, ...] = ()  # article, main, section, body texts in that order


class JDPage(Protocol):
    async def read(self, url: str) -> PageRead: ...


class JobModelCache(Protocol):
    def get(self, jd_sha256: str, prompt_version: str) -> JobModel | None: ...
    def put(self, jd_sha256: str, prompt_version: str, model: JobModel) -> None: ...


class JobModelExtractor(Protocol):
    async def extract(self, chunks: JobChunks) -> JobModel: ...


@dataclass(frozen=True)
class PostingScratch:
    """What one scored posting keeps in the run's memory: domain objects only, never in graph state."""

    index: int
    posting: ProviderPosting
    identity: str
    jd: str
    model: JobModel
    match: MatchResult


class RunSession(Protocol):
    """Driver-held, run-scoped objects that are not serializable and never enter graph state."""

    def page(self, job_key: str) -> PagePort | None: ...
    def open_page(self, job_key: str, url: str) -> PagePort: ...
    def scratch(self, job_key: str) -> PostingScratch | None: ...
    def keep(self, job_key: str, scratch: PostingScratch) -> None: ...
    def close(self) -> None: ...


class DeliveryPort(Protocol):
    """What the form stage needs from tailoring: review and hand off the tailored pair per posting."""

    async def deliver(
        self,
        items: Iterable[tuple[Job, Route]],
        review: Callable[[DocumentPair], Awaitable[Decision]],
        handoff: Callable[[DocumentPair], None],
    ) -> list[Delivery]: ...


class FormFillPort(Protocol):
    """What the form stage needs from forms: fill and submit one posting behind the gate."""

    async def apply(
        self, job: Job, pair: DocumentPair, page: PagePort, resume_path: str, letter_path: str | None = None
    ) -> ApplyResult: ...


class InterruptHandler(Protocol):
    """Driver callback for one pending interrupt; KeyboardInterrupt propagates and stops the run as paused."""

    def __call__(self, payload: InterruptPayload) -> ResumeValue: ...


class SubmitLedger(Protocol):
    """Persist a submit reservation before the click; False when already reserved, so never click (D22)."""

    def reserve(self, idem_key: str, run_id: str, key: str) -> bool: ...


class RunLease(Protocol):
    """An acquired run lock; releasing twice is harmless."""

    def release(self) -> None: ...


class RunLock(Protocol):
    """A non-blocking advisory lock: a releasable lease, or None while another run or resume holds it (R8)."""

    def try_acquire(self) -> RunLease | None: ...


class OutcomeStore(Protocol):
    """Append-only posting outcomes; ``record`` is idempotent on (run_id, key, outcome) (D14)."""

    def latest(self) -> Mapping[str, SeenRecord]: ...
    def record(self, run_id: str, key: str, row: OutcomeRecord) -> None: ...
    def parked(self) -> Sequence[ParkedRecord]: ...


class ResolvePort(Protocol):
    """Resolve split (D21): list parked, batch questions, close; backed by ResolveService."""

    def pending(self, parked: Sequence[ParkedRecord]) -> Sequence[ParkedItem]: ...
    def questions(self, selected: Sequence[str]) -> Sequence[QuestionItem]: ...
    def close(self, key: str) -> None: ...


class FormStepPort(Protocol):
    """Step API of the form service (S5): fill stops at CAPTCHA/review, submit is the single click."""

    async def fill(
        self,
        page: PagePort,
        job: Job,
        pair: DocumentPair,
        cursor: FormCursor | None,
        *,
        resume_path: str,
        letter_path: str | None = None,
        recheck: bool = False,
        resume_context: str | None = None,
    ) -> FillStep: ...

    async def submit(self, page: PagePort, cursor: FormCursor) -> SubmitStep: ...
