"""What one search looks for."""

from __future__ import annotations

from job_automation.jobs.domain.models import DomainModel
from job_automation.jobs.domain.search_plan import SearchPlan


class SearchQuery(DomainModel):
    plan: SearchPlan
    country_code: str
    region: str | None = None
    city: str | None = None
