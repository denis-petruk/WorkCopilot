"""Lazy JD fetch (45a D3): a listed posting's detail GET runs at the JD step; a transient failure is retried."""

from __future__ import annotations

import asyncio
from collections import Counter
from dataclasses import replace
from pathlib import Path

import httpx

from job_automation.infrastructure.search.greenhouse import GreenhouseAdapter
from job_automation.infrastructure.storage.outcome_repo import SQLiteOutcomeStore
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.jobs.application.pipeline import RunReport, posting_key, resolve_jd, run_pipeline
from job_automation.jobs.domain.models import JobAlias, JobPostingFacts, JobSourceKey, ProviderPosting
from job_automation.jobs.ports import PageRead, SearchQuery
from tests.support.pipeline_fakes import FULL, _Fakes

_API = "https://boards-api.greenhouse.io/v1/boards/example/jobs"
_QUERY = SearchQuery(
    query_ordinal=0, title="Python Developer", country_code="CA", work_mode="remote",
    providers=("greenhouse",), greenhouse_board="example",
)  # fmt: skip


async def _no_sleep(_: float) -> None:
    return None


def _run(db: SQLiteDatabase, run_id: str, detail_down: bool, gets: Counter[str]) -> tuple[RunReport, _Fakes]:
    """One run over the same database: a fresh adapter and fakes, as a new process would build them."""

    def handle(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        gets[url] += 1
        if url == _API:  # listing rows carry no ``content`` key, so both postings are deferred
            rows = [
                {"id": i, "title": "Python Developer", "company_name": f"Example {i}",
                 "location": {"name": "Remote - Canada"},
                 "absolute_url": f"https://job-boards.greenhouse.io/example/jobs/{i}"}
                for i in (1, 2)
            ]  # fmt: skip
            return httpx.Response(200, json={"jobs": rows})
        if url == f"{_API}/1" and detail_down:
            return httpx.Response(503)
        assert url in (f"{_API}/1", f"{_API}/2"), url
        return httpx.Response(200, json={"content": f"<p>{FULL}</p>"})

    adapter = GreenhouseAdapter(page_size=10, transport=httpx.MockTransport(handle), sleep=_no_sleep)

    async def search(query: SearchQuery) -> tuple[ProviderPosting, ...]:
        return (await adapter.search(query)).postings

    fakes = _Fakes([])
    ports = replace(
        fakes.ports(), run_id=run_id, query=_QUERY, search=search, describe=adapter.describe,
        search_stats=adapter.stats, outcomes=SQLiteOutcomeStore(db, lambda key: False), record=None, jd_page=None,
    )  # fmt: skip
    return asyncio.run(run_pipeline(ports, max_requests=1, backoff=0.0)), fakes


def test_transient_detail_failure_is_retried_next_run(tmp_path: Path) -> None:  # S45A-02 (detail retry)
    db = SQLiteDatabase(tmp_path / "application.db")
    db.apply_migrations()
    gets: Counter[str] = Counter()

    first, fakes = _run(db, "run-1", detail_down=True, gets=gets)
    assert [url for url in gets if "content" in url] == []
    assert gets[_API] == 1 and gets[f"{_API}/1"] == 3 and gets[f"{_API}/2"] == 1  # three tries, then failed
    one = next(p for p in first.postings if p.reason == "jd_unavailable")
    assert (one.status, one.last_step) == ("failed", "jd")
    assert first.stopped != "error" and len(fakes.extracted) == 1  # the run went on with the other posting
    assert first.search.boards_listed == 1 and first.search.descriptions_fetched == 1
    stored = SQLiteOutcomeStore(db, lambda key: False).latest()
    assert [(r.outcome, r.reason) for r in stored.values() if r.reason == "jd_unavailable"] == [
        ("failed", "jd_unavailable")
    ]

    gets.clear()
    second, fakes = _run(db, "run-2", detail_down=False, gets=gets)
    assert gets[f"{_API}/1"] == 1  # precheck routes the failed posting to a retry; the detail is fetched again
    assert all(p.reason != "jd_unavailable" for p in second.postings)
    assert second.search.descriptions_fetched == 1  # the other posting is already handled: no detail GET
    assert len(fakes.extracted) == 1 and "3+ years of Python" in fakes.extracted[0]


def test_deferred_posting_without_describe_fails_closed() -> None:  # D3: never a silent empty JD
    posting = ProviderPosting(
        alias=JobAlias(
            source=JobSourceKey(provider="greenhouse", provider_job_id="example:1"),
            url="https://job-boards.greenhouse.io/example/jobs/1",
        ),
        facts=JobPostingFacts(title="Python Developer", company="Example 1", remote_country_codes=()),
        description=None,
        description_issue="deferred",
        apply_url="https://job-boards.greenhouse.io/example/jobs/1",
    )
    calls: list[str] = []

    async def describe(item: ProviderPosting) -> str:
        calls.append(posting_key(item))
        return FULL

    def locate(read: PageRead) -> str:
        raise AssertionError("a Greenhouse posting never reads a JD page")

    assert asyncio.run(resolve_jd(posting, None, locate)) == "jd_not_found"
    assert asyncio.run(resolve_jd(posting, None, locate, describe)) == FULL and len(calls) == 1
