"""Job search application contracts and ports."""

from __future__ import annotations

from typing import Annotated, Final, Protocol

from pydantic import Field

from job_automation.jobs.domain.models import DomainModel, JobModel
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


class JobModelCache(Protocol):
    def get(self, jd_sha256: str, prompt_version: str) -> JobModel | None: ...
    def put(self, jd_sha256: str, prompt_version: str, model: JobModel) -> None: ...
