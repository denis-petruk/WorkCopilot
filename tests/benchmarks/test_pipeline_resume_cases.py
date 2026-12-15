"""S31-04..S31-07 (S19): the 11-pipeline resume cases run fresh graphs on one tmp run-state.db, offline."""

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path
from typing import Any

import pytest

from job_automation.benchmarks import runner
from job_automation.benchmarks.pipeline import (
    CASES_ROOT,
    SPLITS,
    _ResumeCase,
    _score_resume,
    passes,
    run_benchmark,
    run_resume_benchmark,
    summarize,
    summarize_resume,
)

SCENARIOS = {
    "captcha",
    "doc_review",
    "final_review",
    "crash_after_tailor",
    "parked_next_run",
    "skip_reevaluated",
    "error_after_tailor",
    "park_then_next_ranked",
    "gate_parked_approve",
}


@pytest.mark.parametrize("split", SPLITS)
def test_resume_cases_cover_every_scenario(split: str) -> None:  # S31-03..S31-07
    rows = run_resume_benchmark(split)
    assert {r["scenario"] for r in rows} >= SCENARIOS
    assert all(r["resume_ok"] is not None for r in rows)


@pytest.mark.parametrize("split", SPLITS)
def test_pipeline_resume_cases(split: str) -> None:  # S31-04..S31-07 (resume_accuracy, repeated calls)
    rows = run_resume_benchmark(split)
    held = summarize_resume(rows)
    assert held["resume_accuracy"] == 1.0
    assert held["repeated_calls_after_resume"] == 0.0
    assert held["route_accuracy"] == 1.0
    fresh = [r for r in run_benchmark(split) if "resume_ok" not in r]
    assert fresh
    assert held["calls_per_posting"] <= MAX_CALLS_PER_POSTING  # [P4-F6] owner decision (b)


MAX_CALLS_PER_POSTING = 2  # the gate in benchmarks.pipeline.passes (max_calls_per_posting <= 2)


@pytest.mark.parametrize("split", SPLITS)
def test_resumed_process_redoes_no_completed_node(split: str) -> None:  # [P4-F6] owner decision (b), strict no-redo
    scenarios = {"crash_after_tailor", "doc_review", "final_review", "captcha"}
    rows = [r for r in run_resume_benchmark(split) if r["scenario"] in scenarios]
    assert rows
    for row in rows:
        runs = _runs(split, row["case_id"])
        resumed = [p for p, run in zip(row["processes"], runs, strict=True) if run.get("resume")]
        assert resumed, row["case_id"]
        assert all(p["extracted"] == 0 and p["tailored"] == 0 and p["queries"] == 0 for p in resumed), row["case_id"]
        assert _no_redo_holds(row, runs), row["case_id"]


def test_no_redo_check_fails_when_a_call_repeats() -> None:  # red evidence: a resumed process that re-extracts
    case = {
        "id": "x", "scenario": "crash_after_tailor", "postings": [], "runs": [{}, {"resume": True}],
        "expect": {"runs": [{}, {}], "outcomes": {}},
    }  # fmt: skip
    first = {"extracted": 1, "tailored": 1, "queries": 1, "calls": 2, "postings": 1, "requests": 1}
    second = {"extracted": 1, "tailored": 0, "queries": 0, "calls": 1, "postings": 1, "requests": 0}
    row = _score_resume(case, _ResumeCase(case), [first, second], 1.0)
    assert row["processes"][1]["extracted"] == 1  # the strict check above would reject this row
    assert _no_redo_holds(row, [{}, {"resume": True}]) is False  # review-5 F7: the check rejects the repeat


def _no_redo_holds(row: dict[str, Any], runs: list[dict[str, object]]) -> bool:
    """The strict no-redo check: every resumed process made 0 extract, tailor and search calls."""
    resumed = [p for p, run in zip(row["processes"], runs, strict=True) if run.get("resume")]
    return bool(resumed) and all(p["extracted"] == 0 and p["tailored"] == 0 and p["queries"] == 0 for p in resumed)


def _runs(split: str, case_id: str) -> list[dict[str, object]]:
    data = json.loads((CASES_ROOT / split / "resume-v1.json").read_text(encoding="utf-8"))
    return next(c["runs"] for c in data["cases"] if c["id"] == case_id)


def test_resume_metrics_registered_for_the_pass_rule() -> None:  # S31-04, D10 (done-when: bench 11-pipeline)
    assert runner.MINIMUMS["11-pipeline"]["resume_accuracy"] == 1.0
    assert runner.MAXIMUMS["11-pipeline"]["repeated_calls_after_resume"] == 0.0
    assert runner._DATASETS["11-pipeline"] == "11-pipeline-v4"  # stage-35 D16/S8 dataset bump
    assert passes(summarize(run_benchmark("held-out")))


def test_wrong_expected_resume_outcome_fails(tmp_path: Path) -> None:  # S31-05 (failure path)
    shutil.copytree(CASES_ROOT, tmp_path / "cases")
    path = tmp_path / "cases" / "held-out" / "resume-v1.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["cases"][0]["expect"]["outcomes"] = {next(iter(data["cases"][0]["expect"]["outcomes"])): "failed"}
    path.write_text(json.dumps(data), encoding="utf-8")
    held = summarize_resume(run_resume_benchmark("held-out", tmp_path / "cases"))
    assert held["resume_accuracy"] < 1.0 and not passes(summarize(run_benchmark("held-out", tmp_path / "cases")))


def test_main_summary_excludes_resume_rows() -> None:  # F6 (review-4): resume rows never dilute the 11-pipeline cost
    rows = run_benchmark("held-out")
    assert any("resume_ok" in r for r in rows)
    fresh = [r for r in rows if "resume_ok" not in r]
    main, resume = summarize(rows), summarize_resume(rows)
    for name in ("calls_per_posting", "max_calls_per_posting", "p50_ms", "deterministic_share", "route_accuracy"):
        assert main[name] == summarize(fresh)[name], name
    assert main["calls_per_posting"] == 1.2105  # stage-35 D16/S8: held-out figure after the S8 11-pipeline cases
    assert (main["resume_accuracy"], main["repeated_calls_after_resume"]) == (
        resume["resume_accuracy"],
        resume["repeated_calls_after_resume"],
    )


def test_resume_cost_counts_every_process() -> None:  # F6: a call repeated after a resume shows up in the cost
    case = {
        "id": "x", "scenario": "doc_review", "postings": [], "runs": [{}, {"resume": True}],
        "expect": {"runs": [{}, {}], "outcomes": {}},
    }  # fmt: skip
    world = _ResumeCase(case)
    first = {"extracted": 1, "tailored": 1, "queries": 1, "calls": 2, "postings": 1, "requests": 1}
    second = {"extracted": 1, "tailored": 0, "queries": 0, "calls": 3, "postings": 1, "requests": 0}  # re-extracted
    row = _score_resume(case, world, [first, second], 1.0)
    assert row["calls"] == 3 and row["postings"] == 2 and row["repeated"] == 1


def test_resume_runs_leave_no_files_outside_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # S31-04
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    run_resume_benchmark("tuning")
    assert list(tmp_path.iterdir()) == []  # every run-state.db lives under a temporary directory that is removed
