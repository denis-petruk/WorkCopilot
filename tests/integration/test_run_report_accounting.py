"""S41-02/03/04b: report accounting counts each duplicate and parked posting once; country inheritance is traced."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from job_automation.benchmarks.forms import make_pair
from job_automation.jobs.application.pipeline import (
    PipelinePorts,
    PostingOutcome,
    RunReport,
    TailoredPosting,
    posting_key,
    run_pipeline,
)
from job_automation.jobs.domain.models import Job, JobLocation, JobModel, SkillReq
from job_automation.jobs.ports import JobChunks
from job_automation.orchestration.run_graph import _compile
from tests.integration.test_run_graph_same_run_park import _ClickThenRaise, _ports, _store
from tests.support.pipeline_fakes import _Fakes, posting
from tests.support.run_graph_fakes import ScriptedHandler


def _run(ports: PipelinePorts, max_requests: int = 1) -> RunReport:
    return asyncio.run(run_pipeline(ports, max_requests=max_requests, backoff=0.0))


def test_report_duplicates_reconcile() -> None:  # S41-02
    a, b, c = posting("a"), posting("b"), posting("c")
    fakes = _Fakes([a, b, c, a, b])  # two repeated listings among five screened
    report = _run(fakes.ports())
    assert report.counts.screened == 5
    assert report.counts.duplicates == 2
    assert report.counts.screened - report.counts.duplicates == len(report.postings)


def test_repeated_duplicate_occurrences_reconcile() -> None:  # S41-02
    a = posting("a")
    report = _run(_Fakes([a, a, a]).ports())
    assert report.counts.screened == 3
    assert report.counts.duplicates == 2
    assert len(report.postings) == 1
    assert report.counts.screened - report.counts.duplicates == len(report.postings)


def test_doc_gate_resolve_form_park_counts_once(tmp_path: Path) -> None:  # S41-03 (count half)
    store, ledger = _store(tmp_path)
    identity = posting_key(posting("good"))
    first = ScriptedHandler(resolve_select=[{"finish": [identity], "close": []}], doc_review=["approve"])
    steps = _ClickThenRaise(["auto_submit"])  # the resolved form parks again (SUBMIT_UNCONFIRMED)

    async def tailor(job: Job) -> TailoredPosting:  # the document gate parks first
        files = {"resume.txt": "Synthetic résumé", "letter.txt": "Synthetic letter"}
        return TailoredPosting(files, ("INVENTED",), (), "parked", ("INVENTED",), 0, pair=make_pair(job.job_id))

    fakes = _Fakes([posting("good")])
    ports = replace(_ports(fakes, store, ledger, first, steps), tailor=tailor)
    report = _run(ports, max_requests=3)
    assert report.counts.parked == 1


def test_country_inherited_trace_emitted() -> None:  # S41-04b
    class _NoCountry(_Fakes):
        async def extract(self, chunks: JobChunks) -> JobModel:
            self.extracted.append(chunks.requirements)
            return JobModel(countries=(), required_skills=(SkillReq(name="Python"),))

    base = posting("located")
    facts = base.facts.model_copy(update={"location": JobLocation(country_code="CA")})
    located = base.model_copy(update={"facts": facts})
    fakes = _NoCountry([located])
    rows: list[dict[str, Any]] = []
    ports = replace(fakes.ports(), trace=rows.append)
    _run(ports)
    inherited = [row for row in rows if row["event"] == "country_inherited"]
    assert len(inherited) == 1
    assert inherited[0]["workflow"] == "run" and inherited[0]["node"] == "extract" and inherited[0]["run_id"] == "run-1"
    written = [data for (key, name), data in fakes.files.items() if name == "job.json"]
    assert written and written[0]["countries"] == ["CA"]


def test_country_trace_failure_does_not_abort_run(caplog: pytest.LogCaptureFixture) -> None:
    class NoCountry(_Fakes):
        async def extract(self, chunks: JobChunks) -> JobModel:
            return JobModel(countries=(), required_skills=(SkillReq(name="Python"),))

    base = posting("located")
    facts = base.facts.model_copy(update={"location": JobLocation(country_code="CA")})
    fakes = NoCountry([base.model_copy(update={"facts": facts})])

    def fail_trace(row: dict[str, Any]) -> None:
        raise OSError("trace unavailable")

    report = _run(replace(fakes.ports(), trace=fail_trace))
    assert report.stopped != "error"
    assert report.postings
    assert "Trace writes dropped: 1" in caplog.text


def test_resolved_outcome_is_not_counted_as_parked() -> None:
    _, run = _compile(_Fakes([]).ports(), 1, 0.0, InMemorySaver())
    run.outcomes.extend((
        PostingOutcome(key="same", last_step="form", status="parked"),
        PostingOutcome(key="same", last_step="form", status="applied"),
    ))
    report = run.report(1)
    assert [p.key for p in report.postings] == ["same"]
    assert [p.status for p in report.postings] == ["applied"]
    assert report.counts.parked == 0
