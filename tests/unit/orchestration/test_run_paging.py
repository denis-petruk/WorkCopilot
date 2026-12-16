"""S41-01/01b: the ranked loop pages past page 1 until the quota, and each loop_stop cause is named."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

import pytest

from job_automation.jobs.application.pipeline import FormOutcome, RunReport, run_pipeline
from job_automation.jobs.domain.models import Job
from tests.support.pipeline_fakes import FULL, _Fakes, posting
from tests.support.run_graph_fakes import VERSIONS, FakeOutcomes

MATCH_FAIL = FULL + " match-fail"  # country outside the synthetic evidence: screened out with a reason


def _good(prefix: str, count: int) -> list[Any]:
    return [posting(f"{prefix}{i}") for i in range(count)]


def _bad(prefix: str, count: int) -> list[Any]:
    return [posting(f"{prefix}{i}", MATCH_FAIL) for i in range(count)]


def _form_applied() -> Any:
    async def form(job: Job, key: str) -> FormOutcome:
        return FormOutcome("applied")

    return form


def _run(fakes: _Fakes, *, cap: int, max_requests: int, search: Any = None) -> RunReport:
    ports = replace(
        fakes.ports(),
        outcomes=FakeOutcomes(),
        versions=lambda: VERSIONS,
        run_max_postings=cap,
        form=_form_applied(),
    )
    if search is not None:
        ports = replace(ports, search=search)
    return asyncio.run(run_pipeline(ports, max_requests=max_requests, backoff=0.0))


def test_run_pages_past_page1_until_quota() -> None:  # S41-01 (happy)
    # page 1: one eligible; page 2: none eligible; page 3: two more eligible -> 3 postings, 3 requests.
    page1 = [*_good("g", 1), *_bad("b", 9)]
    page2 = _bad("c", 10)
    page3 = [*_good("h", 2), *_bad("d", 8)]
    fakes = _Fakes([*page1, *page2, *page3])
    report = _run(fakes, cap=3, max_requests=3)
    assert [q.offset for q in fakes.queries] == [0, 10, 20]  # pages 2-3 were fetched
    assert len(fakes.tailored) == 3
    assert report.counts.tailored == 3
    assert report.loop_stop == "quota_met"


@pytest.mark.parametrize(
    ("postings", "cap", "max_requests", "expected"),
    [
        pytest.param([*_good("q", 3), *_bad("qb", 7)], 3, 3, "quota_met", id="quota-met"),
        pytest.param([*_good("r", 1), *_bad("rb", 9)], 3, 1, "requests_exhausted", id="requests-exhausted"),
        pytest.param([], 3, 3, "no_more_results", id="eof-no-results"),
    ],
)
def test_run_loop_stop_causes(postings: list[Any], cap: int, max_requests: int, expected: str) -> None:  # S41-01b
    report = _run(_Fakes(postings), cap=cap, max_requests=max_requests)
    assert report.loop_stop == expected


def test_run_loop_stop_error_when_jobspy_raises() -> None:  # S41-01b (failure): fail-closed, no further fetch
    fakes = _Fakes([*_good("e", 1), *_bad("eb", 9)])
    calls: list[int] = []

    async def search(query: Any) -> list[Any]:
        calls.append(query.offset)
        raise OSError("synthetic provider down")

    report = _run(fakes, cap=3, max_requests=3, search=search)
    assert report.loop_stop == "error"
    assert calls == [0] and fakes.tailored == []
