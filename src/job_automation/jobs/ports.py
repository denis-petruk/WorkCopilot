"""Job search application contracts and ports."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Annotated, Final, Literal, Protocol, Self

from pydantic import Field, model_validator

from job_automation.jobs.domain.models import (
    DomainModel,
    Job,
    JobChunks,
    JobModel,
    MatchResult,
    ProviderPosting,
)
from job_automation.shared.errors import DomainError

if TYPE_CHECKING:
    from job_automation.forms.application.service import FillStep, FormCursor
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
    from job_automation.tailoring.domain.documents import DocumentPair

__all__ = ["JobChunks"]  # value type owned by the domain, re-exported


class ReviewCancelled(DomainError):
    """The user ended a review without an answer (end of input); nothing is submitted."""

    def __init__(self) -> None:
        super().__init__("review:cancelled")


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


class InterruptHandler(Protocol):
    """Driver callback for one pending interrupt; KeyboardInterrupt propagates and stops the run as paused."""

    def __call__(self, payload: InterruptPayload) -> ResumeValue: ...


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
    """Step API of the form service (S5): fill stops at a CAPTCHA or at the end. There is no submit."""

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
