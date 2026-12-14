"""A PageError in the form stage is recorded failed, prior outcomes stay, resume never registers again (FIX-R2-02)."""

from __future__ import annotations

import asyncio
from dataclasses import replace

from langgraph.checkpoint.memory import InMemorySaver

from job_automation.jobs.application.pipeline import PipelinePorts, resume_pipeline, run_pipeline
from tests.support.pipeline_fakes import _Fakes, posting
from tests.support.run_graph_fakes import VERSIONS, FakeOutcomes, PageErrorForm, stored_reader, synthetic_pair


def _ports(fakes: _Fakes, store: FakeOutcomes, form: PageErrorForm, *, postings: int = 1) -> PipelinePorts:
    return replace(
        fakes.ports(), outcomes=store, versions=lambda: VERSIONS, form=form, checkpointer=InMemorySaver(),
        read=stored_reader(fakes.files), stored_pair=synthetic_pair, run_max_postings=postings,
    )  # fmt: skip


def test_browser_error_records_failed_keeps_prior() -> None:  # FIX-R2-02 failure
    fakes, store = _Fakes([posting("good"), posting("match")]), FakeOutcomes()
    form = PageErrorForm(fails=1, ok_first=1)
    report = asyncio.run(run_pipeline(_ports(fakes, store, form, postings=2), max_requests=3, backoff=0.0))
    assert report.stopped == "error"
    assert sorted(p.status or "" for p in report.postings) == ["applied", "failed"]
    failed = next(p for p in report.postings if p.status == "failed")
    assert failed.detail == "fill"  # S31-D15: detail = step
    rows = sorted((row.outcome, row.reason or "") for _, _, row in store.rows)
    assert rows == [("applied", ""), ("failed", "browser_error")]
    assert "Traceback" not in report.error


def test_resume_after_browser_error_does_not_register_again() -> None:  # FIX-R2-02 happy
    fakes, store, form = _Fakes([posting("good")]), FakeOutcomes(), PageErrorForm(fails=1)
    ports = _ports(fakes, store, form)
    first = asyncio.run(run_pipeline(ports, max_requests=3, backoff=0.0))
    assert first.postings[0].status == "failed"
    second = asyncio.run(resume_pipeline(ports, run_id="run-1"))
    assert second.postings[0].status == "applied"
    assert (form.registrations, form.logins) == (1, 1)


def test_repeated_browser_error_parks_retry_limit() -> None:  # FIX-R2-02 failure
    fakes, store, form = _Fakes([posting("good")]), FakeOutcomes(), PageErrorForm(fails=99)
    ports = _ports(fakes, store, form)
    asyncio.run(run_pipeline(ports, max_requests=3, backoff=0.0))
    for _ in range(5):
        if store.rows[-1][2].outcome == "parked":
            break
        asyncio.run(resume_pipeline(ports, run_id="run-1"))
    assert (store.rows[-1][2].outcome, store.rows[-1][2].reason) == ("parked", "RETRY_LIMIT")
    assert form.calls <= 4 and form.registrations == 1
