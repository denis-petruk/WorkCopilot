"""The 07-run suite drives the real run use case (`run_pipeline`), offline, through application-level ports."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from job_automation.benchmarks import run as suite
from job_automation.benchmarks.forms import Recorded
from job_automation.benchmarks.tailor import build_candidate
from job_automation.infrastructure.llm.tailoring import LLMTailoringWriter
from job_automation.infrastructure.storage.document_repo import FileDocumentRepository
from job_automation.jobs.application import pipeline
from job_automation.jobs.domain.models import Job
from job_automation.shared.llm_counting import CountingLLMPort
from job_automation.tailoring.application.files import tailored_files
from job_automation.tailoring.application.service import Decision, TailoringService


def test_suite_calls_run_pipeline_once_per_run(monkeypatch: pytest.MonkeyPatch) -> None:
    runs: list[pipeline.RunReport] = []
    real = pipeline.run_pipeline

    async def spy(ports: pipeline.PipelinePorts, **kwargs: Any) -> pipeline.RunReport:
        report = await real(ports, **kwargs)
        runs.append(report)
        return report

    monkeypatch.setattr(suite, "run_pipeline", spy)
    rows = suite.run_benchmark("held-out")
    assert runs and all(r.form_status != "not_run" or r.stopped != "after_tailoring" for r in runs)
    assert sum(r["postings"] for r in rows) == len(runs)
    assert all(r["route_ok"] and r["budget_ok"] for r in rows)


def test_outcome_label_carries_the_first_form_reason() -> None:
    parked = pipeline.RunReport(
        run_id="r", last_step="form", stopped="after_form", form_status="parked", form_reasons=("revision_limit", "x"),
        next_step="",
    )
    assert suite._label(parked) == "parked:revision_limit"
    applied = parked.model_copy(update={"form_status": "applied", "form_reasons": ()})
    assert suite._label(applied) == "applied"


def test_revision_limit_and_form_error_cases_expect_their_reason() -> None:
    expected = {
        case["case_id"]: case["expected"]["outcomes"]
        for split in suite.SPLITS
        for case in json.loads((suite.CASES_ROOT / split / "cases-v2.json").read_text(encoding="utf-8"))["cases"]
    }
    assert expected["t-revision-limit-no-submit"] == ["parked:revision_limit"]
    assert expected["h-form-error-parked"] == ["parked:skipped:ERROR"]


def test_tailor_and_run_make_the_same_writer_calls_per_posting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:  # QTW-02
    delivered: list[Job] = []
    real = TailoringService.deliver

    async def spy(self: TailoringService, items: Any, review: Any, handoff: Any) -> Any:
        delivered.extend(job for job, _ in items)
        return await real(self, items, review, handoff)

    monkeypatch.setattr(TailoringService, "deliver", spy)
    shared: list[Job] = []
    real_files = tailored_files

    async def files_spy(service: TailoringService, job: Job, **kwargs: Any) -> Any:
        shared.append(job)
        return await real_files(service, job, **kwargs)

    monkeypatch.setattr(suite, "tailored_files", files_spy)  # the step `run` wires in bootstrap
    case = next(
        c
        for c in json.loads((suite.CASES_ROOT / "tuning" / "cases-v2.json").read_text(encoding="utf-8"))["cases"]
        if c["case_id"] == "t-eligible-final-review"
    )
    report, _ = suite.drive(case, tmp_path / "run")  # the real run_pipeline path
    assert report["outcomes"] == ["applied"] and len(delivered) == 1 and len(shared) == 1

    writer = CountingLLMPort(Recorded(case["responses"]["MODEL_WRITER"]))
    candidate = build_candidate(suite._CANDIDATE)
    service = TailoringService(
        port=LLMTailoringWriter(writer), repository=FileDocumentRepository(tmp_path / "tailor"),
        candidate=lambda: candidate,
    )

    async def approve(pair: Any) -> Decision:
        return Decision("approve")

    asyncio.run(service.deliver([(delivered[0], "advance")], approve, lambda _: None))  # what `tailor` does
    assert writer.dispatched_calls == report["calls"]["MODEL_WRITER"] > 0


def test_run_suite_result_is_scored_by_the_reason_aware_scorer() -> None:
    result = json.loads((suite.CASES_ROOT / "results.json").read_text(encoding="utf-8"))
    assert result["scorer_version"] == "07-run-v2"
