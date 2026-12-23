"""Job search application contracts and ports."""

from __future__ import annotations

from typing import Annotated, Final, Literal, Protocol

from pydantic import Field

from job_automation.jobs.domain.models import (
    DomainModel,
    JobModel,
    ProviderPosting,
)
from job_automation.jobs.domain.search_plan import SearchPlan

CATALOG_BOARDS: Final = "*"
"""Board value meaning "every active board of the shipped catalog"; a comma list stays a 1-5 slug debug list."""

GreenhouseBoards = Annotated[
    str, Field(pattern=r"^(\*|[A-Za-z0-9_-]{1,100}(,[A-Za-z0-9_-]{1,100}){0,4})$")
]


class SearchQuery(DomainModel):
    plan: SearchPlan
    country_code: str
    region: str | None = None
    city: str | None = None
    greenhouse_board: GreenhouseBoards


CoverageStatus = Literal[
    "exhausted_supported_search",
    "timeout",
    "rate_limited",
    "needs_human",
    "unavailable",
    "bad_response",
    "coverage_unknown",
]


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


class BoardSearchResult(DomainModel):
    postings: tuple[ProviderPosting, ...]
    coverage: tuple[CoverageStatus, ...]  # one per board
    matched: int = 0  # postings that passed location and title, before handled ones were removed


class JobModelCache(Protocol):
    def get(self, jd_sha256: str, prompt_version: str) -> JobModel | None: ...
    def put(self, jd_sha256: str, prompt_version: str, model: JobModel) -> None: ...
