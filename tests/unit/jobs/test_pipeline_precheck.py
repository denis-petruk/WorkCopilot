"""Bounded batch fetch and pre-check before any browser or model work (S11-01, S11-02)."""

from __future__ import annotations

import asyncio

from job_automation.jobs.application.pipeline import Batches, posting_key, precheck
from job_automation.jobs.domain.models import JobAlias, JobPostingFacts, JobSourceKey, ProviderPosting
from job_automation.jobs.ports import SearchQuery


def posting(n: int, *, apply_url: str | None = None) -> ProviderPosting:
    return ProviderPosting(
        alias=JobAlias(
            source=JobSourceKey(provider="indeed", provider_job_id=f"job-{n}"),
            url=f"https://www.indeed.com/viewjob?jk=job-{n}",
        ),
        facts=JobPostingFacts(title="Python Developer", company=f"Example {n}", remote_country_codes=()),
        description="Synthetic description.",
        apply_url=apply_url or f"https://jobs.example.test/{n}",
    )


QUERY = SearchQuery(
    query_ordinal=0, title="Python Developer", country_code="CA", work_mode="remote", providers=("indeed",)
)


class _Search:
    def __init__(self, postings: list[ProviderPosting]) -> None:
        self.postings, self.offsets = postings, list[int]()

    async def __call__(self, query: SearchQuery) -> list[ProviderPosting]:
        self.offsets.append(query.offset)
        return self.postings[query.offset : query.offset + 10]


async def _take(batches: Batches, limit: int = 100) -> list[ProviderPosting]:
    taken: list[ProviderPosting] = []
    async for item in batches:
        taken.append(item)
        if len(taken) == limit:
            break
    return taken


class _Sleeps(list[float]):
    async def __call__(self, seconds: float) -> None:
        self.append(seconds)


def test_ten_posting_batch_makes_one_request() -> None:  # S11-01
    search, sleeps = _Search([posting(n) for n in range(10)]), _Sleeps()
    batches = Batches(search, QUERY, max_requests=3, backoff=2.0, sleep=sleeps)
    assert len(asyncio.run(_take(batches, 10))) == 10
    assert (batches.requests, search.offsets, sleeps, batches.capped) == (1, [0], [], False)


def test_request_cap_pages_by_offset_with_backoff() -> None:  # S11-01
    search, sleeps = _Search([posting(n) for n in range(40)]), _Sleeps()
    batches = Batches(search, QUERY, max_requests=3, backoff=2.0, sleep=sleeps)
    assert len(asyncio.run(_take(batches))) == 30
    assert (batches.requests, search.offsets, sleeps, batches.capped) == (3, [0, 10, 20], [2.0, 2.0], True)


def test_short_or_empty_batch_stops_without_another_request() -> None:  # S11-01
    empty = Batches(_Search([]), QUERY, max_requests=3, backoff=2.0, sleep=_Sleeps())
    assert (asyncio.run(_take(empty)), empty.requests, empty.capped) == ([], 1, False)
    short = Batches(_Search([posting(n) for n in range(4)]), QUERY, max_requests=3, backoff=2.0, sleep=_Sleeps())
    assert (len(asyncio.run(_take(short))), short.requests) == (4, 1)


def test_precheck_skips_duplicates_and_applied() -> None:  # S11-02
    fresh, again, old, done, applied = posting(1), posting(1), posting(2), posting(3), posting(4)
    seen = {posting_key(old): "skipped", posting_key(done): "tailored"}
    batch_seen: set[str] = set()

    def is_applied(item: ProviderPosting) -> bool:
        return item is applied

    assert precheck(fresh, batch_seen, seen, is_applied) is None
    assert precheck(again, batch_seen, seen, is_applied) == "duplicate"
    assert precheck(old, batch_seen, seen, is_applied) == "duplicate"
    assert precheck(done, batch_seen, seen, is_applied) == "duplicate"  # S13: legacy tailored no longer applied (D16)
    assert precheck(applied, batch_seen, seen, is_applied) == "applied"
    assert batch_seen == {posting_key(fresh), posting_key(applied)}
    assert precheck(old, set(), seen, lambda _: True) == "duplicate"


def test_posting_key_uses_the_apply_key() -> None:  # S11-02
    assert posting_key(posting(1, apply_url="https://jobs.example.test/1?utm_source=x")) == posting_key(posting(1))
