"""JobSpy scraper adapter implementing application.ports.JobBoardScraper."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Sequence
from typing import Any

from domain.search import SearchQuery

logger = logging.getLogger(__name__)

_JOBSPY_COUNTRIES: dict[str, str] = {
    "CA": "Canada",
    "US": "USA",
}

_JOBSPY_COLUMNS: tuple[str, ...] = (
    "id",
    "site",
    "title",
    "company",
    "location",
    "job_url",
    "job_url_direct",
    "description",
    "job_type",
    "interval",
    "min_amount",
    "max_amount",
    "currency",
    "is_remote",
    "job_level",
    "company_description",
    "work_from_home_type",
)


class JobSpyScraper:
    """Scrapes job boards via python-jobspy with per-site fault isolation and normalized dicts."""

    def __init__(self, *, scrape_fn: Callable[..., Any] | None = None) -> None:
        self._scrape_fn = scrape_fn

    def scrape(
        self,
        search: SearchQuery,
        *,
        sites: Sequence[str] = ("indeed", "linkedin"),
        results_wanted: int = 20,
        hours_old: int = 168,
        default_country: str = "Canada",
    ) -> list[dict[str, Any]]:
        import pandas as pd

        scrape_jobs = self._scrape_fn
        if scrape_jobs is None:
            from jobspy import scrape_jobs as _jobspy_scrape

            scrape_jobs = _jobspy_scrape

        country_indeed = _JOBSPY_COUNTRIES.get(search.country_code or "", default_country)
        records: list[dict[str, Any]] = []

        for site in sites:
            try:
                frame = scrape_jobs(
                    site_name=[site],
                    search_term=search.role,
                    location=search.location,
                    results_wanted=results_wanted,
                    hours_old=hours_old,
                    is_remote=search.is_remote,
                    country_indeed=country_indeed,
                )
            except Exception as exc:
                logger.warning("JobSpy scrape failed for site '%s' (isolated): %s", site, exc)
                continue

            if frame is None or frame.empty:
                continue

            subset = frame.reindex(columns=list(_JOBSPY_COLUMNS))
            subset = subset.astype(object).where(pd.notnull(subset), None)
            records.extend(json.loads(subset.to_json(orient="records", date_format="iso")))

        return records
