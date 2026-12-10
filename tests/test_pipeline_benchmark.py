"""Stage 11 benchmark runs offline and its pass rule rejects a wrong route."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from job_automation.bench import main
from job_automation.pipeline_benchmark import CASES_ROOT, passes, run_benchmark, summarize


def test_bench_11_pipeline_passes_offline(capsys: pytest.CaptureFixture[str]) -> None:  # S11-01..S11-09
    assert main(["11-pipeline"]) == 0
    assert capsys.readouterr().out.rstrip().endswith("PASS")
    held = summarize(run_benchmark("held-out"))
    assert held["max_calls_per_posting"] <= 2 and held["jobspy_requests_per_run"] == 1


def test_wrong_expected_route_fails_the_pass_rule(tmp_path: Path) -> None:
    shutil.copytree(CASES_ROOT, tmp_path / "cases")
    path = tmp_path / "cases" / "held-out" / "cases-v1.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["cases"][0]["outcomes"] = ["tailored"]
    path.write_text(json.dumps(data), encoding="utf-8")
    held = summarize(run_benchmark("held-out", tmp_path / "cases"))
    assert held["route_accuracy"] < 1.0 and not passes(held)
