"""Job search application contracts and ports."""

from __future__ import annotations

from typing import Literal, Protocol, Self

from pydantic import Field, model_validator

from job_automation.jobs.models import (
    DomainModel,
    Job,
    JobDescription,
    JobFingerprint,
    JobPreferences,
    JobPreferencesPayload,
    JobRequirements,
    JobSourceKey,
    ProviderPosting,
    SearchTarget,
)
from job_automation.shared.errors import DomainError

RunPhase = Literal[
    "queueing",
    "preparing",
    "interrupted_queueing",
    "interrupted_preparing",
    "complete",
    "partial",
]

Route = Literal["drop", "close", "advance", "park"]
Eligibility = Literal["met", "failed", "unknown"]


class Score(DomainModel):
    value: float
    gaps: tuple[str, ...]
    possible: int


UnresolvedReason = Literal[
    "needs_human",
    "missing_description",
    "incomplete_description",
    "description_too_large_for_model",
    "incomplete_requirements",
    "invalid_requirements",
    "model_unavailable",
    "model_timeout",
    "job_changed",
    "no_scorable_qualifications",
]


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
    cache: Literal["hit", "fresh", "repaired"] | None = None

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


class SearchQuery(DomainModel):
    query_ordinal: int = Field(ge=0)
    title: str
    country_code: str
    region: str | None = None
    city: str | None = None
    work_mode: Literal["onsite", "hybrid", "remote"]
    providers: tuple[Literal["indeed", "linkedin"], ...]
    offset: int = Field(0, ge=0)


class LookupCoverage(DomainModel):
    query_ordinal: int = Field(ge=0)
    provider: Literal["indeed", "linkedin"]
    status: Literal[
        "exhausted_supported_search",
        "timeout",
        "rate_limited",
        "needs_human",
        "unavailable",
        "bad_response",
        "coverage_unknown",
    ]


class BoardSearchResult(DomainModel):
    postings: tuple[ProviderPosting, ...]
    coverage: tuple[LookupCoverage, ...]


class JobSearchPort(Protocol):
    async def search(self, query: SearchQuery) -> BoardSearchResult: ...


class ExpansionOption(DomainModel):
    option_id: str = Field(min_length=1)
    base_target: SearchTarget
    proposed_target: SearchTarget
    relation: Literal["alias", "adjacent", "related"]


class ExpansionRequest(DomainModel):
    pass_number: Literal[1, 2]
    options: tuple[ExpansionOption, ...]


class ExpansionProposal(DomainModel):
    option_ids: tuple[str, ...]


class JobQueryExpansionPort(Protocol):
    async def propose(self, request: ExpansionRequest) -> ExpansionProposal: ...


class JobExtractionInput(DomainModel):
    job_id: str = Field(min_length=1)
    job_revision: int = Field(gt=0)
    description: JobDescription


class JobExtractionError(DomainError):
    """A job description cannot produce validated requirements."""


class InvalidJobRequirements(JobExtractionError):
    """Model output is internally inconsistent or unsupported by its own evidence."""


class IncompleteJobRequirements(JobExtractionError):
    """The employer's requirements cannot be read completely."""

    partial: JobRequirements | None = None


class JobDescriptionTooLarge(JobExtractionError):
    """A safely stored description exceeds the model input bound."""


class JobExpansionError(DomainError):
    """A title-expansion proposal cannot be used."""


class JobExtractionPort(Protocol):
    prompt_version: str
    model_contract: str

    async def extract(self, request: JobExtractionInput) -> JobRequirements: ...


class ExpansionOutcome(DomainModel):
    pass_number: Literal[1, 2]
    status: Literal["complete", "not_needed", "model_timeout", "model_unavailable", "invalid_proposal"]


class RunJobSearch(DomainModel):
    status: Literal["complete", "partial", "failed", "interrupted"]
    run_id: str | None = None
    preferences_id: str
    preferences_revision: int = Field(gt=0)
    coverage: tuple[LookupCoverage, ...] = ()
    expansion: tuple[ExpansionOutcome, ...] = ()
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
    expansion: tuple[ExpansionOutcome, ...] = ()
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
