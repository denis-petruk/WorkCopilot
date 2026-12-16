"""S41-03/04: report rows retain useful structural reasons and details."""

import asyncio
from dataclasses import replace
from typing import Any

import pytest

from job_automation.jobs.application.pipeline import FormOutcome, run_pipeline
from job_automation.jobs.domain.models import Job, MatchResult
from job_automation.orchestration import run_graph
from tests.support.pipeline_fakes import _Fakes, posting
from tests.support.run_graph_fakes import VERSIONS, FakeOutcomes


@pytest.mark.parametrize("code", ["cookie_blocked", "stuck_no_progress"])
def test_parked_row_has_exact_form_reason_and_detail(code: str) -> None:
    async def form(job: Job, key: str) -> FormOutcome:
        return FormOutcome("parked", (f"form:{code}",))

    fakes = _Fakes([posting("good")])
    ports = replace(fakes.ports(), outcomes=FakeOutcomes(), versions=lambda: VERSIONS, form=form)
    report = asyncio.run(run_pipeline(ports, max_requests=1, backoff=0))
    row = report.postings[0]
    assert row.status == "parked" and row.reason == f"form:{code}"
    assert row.detail.startswith(f"form:{code}; ")


@pytest.mark.parametrize("reasons", [("DOCS:INVENTED",), ("form:cookie_blocked",), ()])
def test_parked_rows_never_empty_reason(reasons: tuple[str, ...]) -> None:
    async def form(job: Job, key: str) -> FormOutcome:
        return FormOutcome("parked", reasons)

    fakes = _Fakes([posting("good")])
    ports = replace(fakes.ports(), outcomes=FakeOutcomes(), versions=lambda: VERSIONS, form=form)
    report = asyncio.run(run_pipeline(ports, max_requests=1, backoff=0))
    assert all(row.reason and row.detail for row in report.postings if row.status == "parked")


def test_skip_detail_hard_years(monkeypatch: pytest.MonkeyPatch) -> None:
    original = run_graph.match_job  # type: ignore[attr-defined]

    def match(*args: Any) -> MatchResult:
        return original(*args).model_copy(update={"reason": "hard_years", "detail": "required 5; actual 1"})

    monkeypatch.setattr(run_graph, "match_job", match)
    fakes = _Fakes([posting("good")])
    ports = replace(fakes.ports(), outcomes=FakeOutcomes(), versions=lambda: VERSIONS)
    report = asyncio.run(run_pipeline(ports, max_requests=1, backoff=0))
    assert report.postings[0].detail == "required 5; actual 1"
