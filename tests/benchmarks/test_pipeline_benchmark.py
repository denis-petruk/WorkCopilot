"""Stage 11 benchmark runs offline and its pass rule rejects a wrong route."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from job_automation.benchmarks import pipeline as pipeline_benchmark
from job_automation.benchmarks.pipeline import CASES_ROOT, passes, run_benchmark, summarize
from job_automation.entrypoints import app


def test_pipeline_benchmark_passes_offline(capsys: pytest.CaptureFixture[str]) -> None:  # S11-01..S11-09
    assert app.main(["bench", "11-pipeline"]) == 0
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


def test_pipeline_benchmark_reports_p50(capsys: pytest.CaptureFixture[str]) -> None:  # GATE-01
    held = summarize(run_benchmark("held-out"))
    recorded = json.loads((CASES_ROOT / "baseline.json").read_text(encoding="utf-8"))["p50_ms"]
    assert held["baseline_p50_ms"] == round(recorded, 2) > 0 and held["p50_ms"] > 0
    assert app.main(["bench", "11-pipeline"]) == 0
    assert "baseline p50 ms" in capsys.readouterr().out


@pytest.mark.parametrize("content", [None, "not json", '{"p50_ms": "slow"}', "{}"])
def test_baseline_missing_is_not_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: str | None
) -> None:  # GATE-01
    path = tmp_path / "baseline.json"
    if content is not None:
        path.write_text(content, encoding="utf-8")
    monkeypatch.setattr(pipeline_benchmark, "BASELINE", path)
    held = summarize(run_benchmark("held-out"))
    assert held["baseline_p50_ms"] == 0.0 and passes(held)
