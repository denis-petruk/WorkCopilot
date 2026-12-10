"""Offline Stage 02 match benchmark: recorded fake responses, no network, no live model."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from job_automation.match_benchmark import CASES_ROOT, main, run_benchmark, summarize


def test_runner_reports_metrics_offline(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """S02-11"""
    metrics = summarize(run_benchmark("tuning"))
    for name in ("dedupe_accuracy", "facts_first_pass", "facts_final", "route_accuracy", "calls_per_posting"):
        assert isinstance(metrics[name], float)
    assert 0.0 <= metrics["deterministic_share"] <= 1.0 and metrics["p50_ms"] >= 0.0
    assert metrics["calls_within_budget"] == 1.0
    assert metrics["facts_first_pass"] < metrics["facts_final"]

    code = main(["--baseline", str(tmp_path / "missing.json"), "--save-dir", str(tmp_path / "out")])
    shown = capsys.readouterr().out
    assert code == 0 and "route accuracy" in shown and "n/a" in shown
    saved = json.loads(next((tmp_path / "out").glob("*.json")).read_text(encoding="utf-8"))
    assert saved["held_out"]["route_accuracy"] == 1.0 and len(saved["commit_sha"]) == 40


def test_held_out_route_accuracy_100() -> None:
    """S02-11"""
    results = run_benchmark("held-out")
    assert len(results) >= 10
    assert [r.case_id for r in results if not r.route_ok] == []
    metrics = summarize(results)
    assert metrics["route_accuracy"] == 1.0 and metrics["calls_within_budget"] == 1.0


def test_reference_answers_not_in_prompts() -> None:
    """S02-11"""
    canaries = 0
    for split in ("tuning", "held-out"):
        results = {r.case_id: r for r in run_benchmark(split)}
        data = json.loads((CASES_ROOT / split / "cases-v1.json").read_text(encoding="utf-8"))
        for case in data["cases"]:
            canary = case["expected"].get("note")
            if canary:
                canaries += 1
                assert all(canary not in prompt for prompt in results[case["case_id"]].prompts)
    assert canaries >= 4


def test_summary_reports_selection_fallback_and_partials() -> None:
    """S10-06"""
    metrics = summarize(run_benchmark("held-out"))
    assert 0.0 < metrics["fallback_share"] < 1.0
    assert metrics["partial_count"] >= 1


def _long_fallback(tmp_path: Path, catalog: list[str]) -> Path:
    data = json.loads((CASES_ROOT / "tuning" / "cases-v1.json").read_text(encoding="utf-8"))
    case = next(c for c in data["cases"] if c["case_id"] == "tuning-long-fallback")
    folder = tmp_path / "-".join(catalog or ["none"]) / "tuning"
    folder.mkdir(parents=True)
    (folder / "cases-v1.json").write_text(json.dumps({**data, "cases": [{**case, "catalog": catalog}]}))
    return folder.parent


def test_draft_uses_case_catalog_not_supported_skills(tmp_path: Path) -> None:  # FS10-01
    [with_catalog] = run_benchmark("tuning", _long_fallback(tmp_path, ["Docker", "Redis"]))
    [without] = run_benchmark("tuning", _long_fallback(tmp_path, []))
    assert '"name":"Docker"' in with_catalog.prompts[-1]
    assert '"name":"Docker"' not in without.prompts[-1]


def test_summary_reports_draft_accuracy_from_the_catalog(tmp_path: Path) -> None:  # FS10-02
    with_catalog = summarize(run_benchmark("tuning", _long_fallback(tmp_path, ["Docker", "Redis"])))
    without = summarize(run_benchmark("tuning", _long_fallback(tmp_path, [])))
    assert 0.0 <= without["draft_accuracy"] < with_catalog["draft_accuracy"] <= 1.0
