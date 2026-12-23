"""Job search application contracts and ports."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Annotated, Final, Literal, Protocol

from pydantic import Field

from job_automation.jobs.domain.models import (
    DomainModel,
    JobChunks,
    JobModel,
    ProviderPosting,
)

__all__ = ["JobChunks"]  # value type owned by the domain, re-exported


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
    providers: tuple[str, ...]
    offset: int = Field(0, ge=0)
    greenhouse_board: GreenhouseBoards | None = None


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
    provider: str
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


class JobModelCache(Protocol):
    def get(self, jd_sha256: str, prompt_version: str) -> JobModel | None: ...
    def put(self, jd_sha256: str, prompt_version: str, model: JobModel) -> None: ...


class JobModelExtractor(Protocol):
    async def extract(self, chunks: JobChunks) -> JobModel: ...
