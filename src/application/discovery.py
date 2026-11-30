"""Use cases for query-based job discovery, relevance filtering, and vacancy-preserving deduplication."""

from __future__ import annotations

import asyncio
import json
from collections import deque
from collections.abc import Sequence
from typing import Any

from application.matching import match_candidate_to_job
from application.ports import ApplicationStore, JobBoardScraper, LLMClient, SkippedJobStore
from application.prompts import SEARCH_QUERY_PROMPT
from domain.candidate import Candidate
from domain.job import Job
from domain.search import RankedJob, SearchQuery, SkippedJob
from domain.text import (
    canonical_job_url,
    extract_job_url,
    normalize_text,
)
from domain.text import (
    company_dedup_key as _company_dedup_key,
)
from domain.text import (
    location_city_key as _location_city_key,
)
from domain.text import (
    title_dedup_key as _title_dedup_key,
)

# Lower number = higher priority when deduplicating across job boards
_SITE_PRIORITY: dict[str, int] = {
    "indeed": 0,
    "linkedin": 1,
}

async def parse_search_query(
    query: str = "",
    *,
    llm: LLMClient,
    candidate: Candidate | None = None,
) -> SearchQuery:
    """Parse a natural-language job query, falling back to Candidate defaults for omitted fields."""
    cleaned = query.strip()
    if not cleaned and candidate is None:
        raise ValueError("Provide a search query or a Candidate profile")
    defaults = candidate.search_defaults() if candidate else None
    defaults_json = json.dumps(defaults, ensure_ascii=False) if defaults else "None"
    prompt = SEARCH_QUERY_PROMPT.format(query=cleaned or "Find relevant jobs", candidate_defaults=defaults_json)
    search = await llm.invoke(prompt, SearchQuery, model_env="MODEL_EXTRACT", num_predict=256)

    if defaults is not None:
        updates: dict[str, Any] = {}
        if search.seniority is None and defaults.get("seniority"):
            updates["seniority"] = defaults["seniority"]
        if not (search.location or "").strip() and defaults.get("city"):
            updates["location"] = defaults["city"]
            if search.country_code is None and defaults.get("country_code"):
                updates["country_code"] = defaults["country_code"]
        elif search.country_code is None and defaults.get("country_code") and not search.location:
            updates["country_code"] = defaults["country_code"]
        if updates:
            search = search.model_copy(update=updates)

    return search


def _site_rank(job: dict[str, Any]) -> int:
    return _SITE_PRIORITY.get(normalize_text(job.get("site")), 2)


def _is_duplicate_vacancy(
    existing: Sequence[tuple[str, str]],
    *,
    city: str,
    site: str,
    job_id: str,
) -> bool:
    """Return True when a posting duplicates a previously accepted vacancy for the same company and title."""
    for existing_city, existing_site in existing:
        if city and existing_city and city != existing_city:
            continue
        if site != existing_site or not job_id:
            return True
    return False


def deduplicate_jobs(
    jobs: Sequence[dict[str, Any]],
    *,
    applied_urls: frozenset[str] = frozenset(),
    applied_fingerprints: frozenset[tuple[str, str, str]] = frozenset(),
) -> list[dict[str, Any]]:
    """Deduplicate postings keeping priority order (Indeed > LinkedIn > other) while preserving distinct vacancies.

    - Same canonical URL -> always deduplicated.
    - Cross-board duplicates with same normalized (company, title) and compatible city -> deduplicated.
    - Same-board postings with different locations or distinct explicit IDs -> preserved as separate vacancies.
    """
    prioritized = sorted(
        jobs,
        key=lambda j: (
            _site_rank(j),
            not bool(str(j.get("description") or "").strip()),
            not bool(j.get("job_url_direct")),
        ),
    )

    seen_urls: set[str] = set()
    seen_vacancies: dict[tuple[str, str], list[tuple[str, str]]] = {}
    unique: list[dict[str, Any]] = []

    for job in prioritized:
        url = canonical_job_url(extract_job_url(job))
        company = _company_dedup_key(job.get("company"))
        title = _title_dedup_key(job.get("title"))
        city = _location_city_key(job.get("location"))
        site = normalize_text(job.get("site"))
        job_id = normalize_text(job.get("id"))

        if (url and url in applied_urls) or (company, title, city) in applied_fingerprints:
            continue
        if url and url in seen_urls:
            continue

        if company and title:
            vacancy_key = (company, title)
            existing = seen_vacancies.get(vacancy_key)
            if existing and _is_duplicate_vacancy(existing, city=city, site=site, job_id=job_id):
                continue

        if url:
            seen_urls.add(url)
        if company and title:
            seen_vacancies.setdefault((company, title), []).append((city, site))
        unique.append(job)

    return unique


def fetch_jobs(
    search: SearchQuery,
    *,
    scraper: JobBoardScraper,
    sites: Sequence[str] = ("indeed", "linkedin"),
    results_wanted: int = 20,
    hours_old: int = 168,
    default_country: str = "Canada",
) -> list[dict[str, Any]]:
    """Fetch postings via scraper port, filter for discipline & seniority, and deduplicate by priority."""
    records = scraper.scrape(
        search,
        sites=sites,
        results_wanted=max(results_wanted * 2, 20),
        hours_old=hours_old,
        default_country=default_country,
    )
    if not records:
        return []

    relevant = [
        job
        for job in records
        if search.matches_posting(
            str(job.get("title") or ""),
            str(job.get("description") or ""),
            str(job.get("job_level") or ""),
        )
    ]
    deduped = deduplicate_jobs(relevant)
    deduped.sort(
        key=lambda j: (
            search.seniority_priority(str(j.get("title") or ""), str(j.get("job_level") or "")),
            _site_rank(j),
        )
    )
    return deduped[:results_wanted]


async def discover_jobs(
    query: str = "",
    *,
    llm: LLMClient,
    scraper: JobBoardScraper,
    candidate: Candidate | None = None,
    sites: Sequence[str] = ("indeed", "linkedin"),
    results_wanted: int = 20,
    hours_old: int = 168,
) -> tuple[SearchQuery, list[dict[str, Any]]]:
    """Parse a natural-language query (using Candidate defaults when omitted) and fetch postings."""
    search = await parse_search_query(query, llm=llm, candidate=candidate)
    jobs = await asyncio.to_thread(
        fetch_jobs,
        search,
        scraper=scraper,
        sites=sites,
        results_wanted=results_wanted,
        hours_old=hours_old,
    )
    return search, jobs


def cleanse_and_rank_jobs(
    *,
    postings: list[dict[str, Any]],
    candidate: Candidate,
    applied_store: ApplicationStore,
    skipped_store: SkippedJobStore,
    search: SearchQuery | None = None,
    applied_urls: frozenset[str] = frozenset(),
    applied_fingerprints: frozenset[tuple[str, str, str]] = frozenset(),
) -> deque[RankedJob]:
    """Whole-batch Python cleansing, deduplication, skip persistence, and deterministic ranking."""
    prioritized = sorted(
        postings,
        key=lambda j: (
            _site_rank(j),
            not bool(str(j.get("description") or "").strip()),
            not bool(j.get("job_url_direct")),
        ),
    )

    seen_urls: set[str] = set()
    seen_vacancies: dict[tuple[str, str], list[tuple[str, str]]] = {}
    ranked_items: list[RankedJob] = []

    for posting in prioritized:
        raw_url = extract_job_url(posting)
        canonical = canonical_job_url(raw_url) or (raw_url or "").strip()
        if not canonical:
            continue

        existing_app = applied_store.get_by_url(canonical) or (
            applied_store.get_by_url(raw_url) if raw_url and raw_url != canonical else None
        )
        if existing_app is not None and existing_app.status in ("applied", "skipped"):
            continue
        if skipped_store.get_by_url(url=canonical) is not None:
            continue

        company_key = _company_dedup_key(posting.get("company"))
        title_key = _title_dedup_key(posting.get("title"))
        city_key = _location_city_key(posting.get("location"))
        site_key = normalize_text(posting.get("site"))
        job_id = normalize_text(posting.get("id"))
        if canonical in applied_urls or (company_key, title_key, city_key) in applied_fingerprints:
            continue

        is_dup = canonical in seen_urls or (
            bool(company_key and title_key)
            and _is_duplicate_vacancy(
                seen_vacancies.get((company_key, title_key), ()),
                city=city_key,
                site=site_key,
                job_id=job_id,
            )
        )
        if is_dup:
            skipped_store.save(
                record=SkippedJob(
                    canonical_url=canonical,
                    reason="duplicate",
                    detail="Duplicate posting in batch",
                    metadata={
                        "company": str(posting.get("company") or ""),
                        "title": str(posting.get("title") or ""),
                    },
                )
            )
            continue

        seen_urls.add(canonical)
        if company_key and title_key:
            seen_vacancies.setdefault((company_key, title_key), []).append((city_key, site_key))

        if search is not None and not search.matches_posting(
            str(posting.get("title") or ""),
            str(posting.get("description") or ""),
            str(posting.get("job_level") or ""),
        ):
            skipped_store.save(
                record=SkippedJob(
                    canonical_url=canonical,
                    reason="obvious_miss",
                    detail="Posting failed SearchQuery.matches_posting",
                )
            )
            continue

        try:
            job = Job.from_posting(posting=posting)
        except ValueError as exc:
            skipped_store.save(
                record=SkippedJob(
                    canonical_url=canonical,
                    reason="obvious_miss",
                    detail=str(exc),
                )
            )
            continue

        if not job.job_url:
            job = job.model_copy(update={"job_url": canonical})
        raw_desc = str(posting.get("description") or "")
        if raw_desc:
            job = job.with_inferred_compensation(raw_desc)

        report = match_candidate_to_job(candidate, job)
        if report.decision == "no-apply":
            skipped_store.save(
                record=SkippedJob(
                    canonical_url=canonical,
                    reason="obvious_miss",
                    detail="; ".join(report.reasons) or "Hard no-apply mismatch",
                )
            )
            continue

        ranked_items.append(RankedJob.from_match(job=job, report=report))

    ranked_items.sort(key=lambda item: (-item.fit_score, item.canonical_url))
    return deque(ranked_items)
