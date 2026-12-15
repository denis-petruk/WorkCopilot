from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest

from job_automation.benchmarks import runner
from job_automation.benchmarks.runner import (
    HISTORY_COLUMNS,
    STAGES,
    HistoryError,
    append_history_rows,
)

ROW_A = ("02-match", "job-model-extract-v6", 0.8132, 1.08, "0.08", 6.73, True)
ROW_B = ("05-resolve", "recommend-v1", 1.0, 1.0, "n/a", 2.5, False)


@pytest.fixture
def docs_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A tmp repo root with a benchmarks dir and a results.json per suite; no git, no suite code runs."""
    bench_dir = tmp_path / "benchmarks"
    bench_dir.mkdir()
    for stage in STAGES:
        path = bench_dir / stage / "results.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        totals = {
            "accuracy": 1.0, "accuracy_metric": "route_accuracy", "accuracy_threshold": 0.85,
            "calls_per_item": 1.0, "determinism_share": None, "p50_ms": 2.0, "gate_passed": True,
        }
        case = {"case_id": f"{stage}-alpha", "passed": True, "score": 1.0, "calls": 1, "latency_ms": 2.0, "reason": ""}
        cases = [case]
        doc = {
            "suite": stage, "dataset": f"{stage}-v1", "scorer_version": f"{stage}-v1", "prompt_version": f"{stage}-p",
            "model": "recorded-fake", "split": "held-out", "generated_at": "2026-12-12",
            "totals": totals, "cases": cases,
        }
        path.write_text(json.dumps(doc), encoding="utf-8")
    monkeypatch.setattr(runner, "_ROOT", tmp_path)
    monkeypatch.setattr(runner, "_provenance", lambda: ("c" * 40, False))
    monkeypatch.setattr(runner, "_current_branch", lambda: "main")
    return bench_dir


def _bench(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    runner.add_arguments(parser)
    return runner.run_benchmarks(parser.parse_args(argv))


def _fake_suites(monkeypatch: pytest.MonkeyPatch) -> None:
    """Offline fake suite runs: every suite passes; no model or suite code runs."""

    def fake_run(stage: str, args: argparse.Namespace, settings: Any = None) -> Any:
        _m, _p, acc, calls, det, _g, _l = STAGES[stage]
        held = {acc: 0.5, calls: 1.0, "p50_ms": 2.0}
        if det is not None:
            held[det] = 0.25
        return {"held-out": held}, True, {}

    monkeypatch.setattr(runner, "_run", fake_run)
    monkeypatch.setattr(runner, "_write_results", lambda stage, payload: None)


def test_read_history_rows_round_trips_append_history_rows(tmp_path: Path) -> None:
    """S23-01 (happy): rows written by append_history_rows read back as dicts keyed by HISTORY_COLUMNS."""
    from job_automation.benchmarks.runner import read_history_rows

    path = tmp_path / "history.csv"
    append_history_rows([ROW_A, ROW_B], ticket="t-1", commit="bbbbbbb", date="2026-12-12", path=path)

    rows = read_history_rows(path)

    assert [tuple(row) for row in rows] == [tuple(HISTORY_COLUMNS)] * 2
    assert [row["suite"] for row in rows] == ["02-match", "05-resolve"]
    assert rows[0]["accuracy"] == "0.8132"
    assert rows[0]["ticket"] == "t-1"
    assert rows[1]["det_share"] == ""
    assert rows[1]["passed"] == "False"


def test_read_history_rows_missing_or_empty_returns_empty(tmp_path: Path) -> None:
    """S23-01 (failure, graceful): a missing or empty history.csv reads as no rows."""
    from job_automation.benchmarks.runner import read_history_rows

    assert read_history_rows(tmp_path / "missing.csv") == []
    empty = tmp_path / "empty.csv"
    empty.write_bytes(b"")
    assert read_history_rows(empty) == []


def test_read_history_rows_foreign_header_raises(tmp_path: Path) -> None:
    """S23-01 (failure): a foreign header raises HistoryError and does not return rows."""
    from job_automation.benchmarks.runner import read_history_rows

    path = tmp_path / "history.csv"
    path.write_bytes(b"date,suite,accuracy\n2026-12-01,02-match,0.8\n")

    with pytest.raises(HistoryError):
        read_history_rows(path)


def test_trends_chart_missing_history_placeholder(
    docs_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S23-01 (failure, graceful): no history.csv -> exit 0, placeholder trends.svg, per-suite SVGs still written."""
    assert not (docs_root / "history.csv").exists()

    assert _bench(["charts"]) == 0

    trends = docs_root / "charts" / "trends.svg"
    assert trends.is_file()
    text = trends.read_text(encoding="utf-8")
    assert "no history" in text.lower()
    assert (docs_root / "charts" / "16-extraction.svg").is_file()
    assert (docs_root / "charts" / "overview.svg").is_file()


def test_trends_chart_foreign_header_fails_closed(docs_root: Path) -> None:
    """S23-01 (failure): a foreign history header -> HistoryError; an existing trends.svg is left unchanged."""
    (docs_root / "history.csv").write_bytes(b"date,suite,accuracy\n2026-12-01,02-match,0.8\n")
    charts = docs_root / "charts"
    charts.mkdir()
    sentinel = b"<svg>previous trends</svg>"
    (charts / "trends.svg").write_bytes(sentinel)

    with pytest.raises(HistoryError):
        _bench(["charts"])

    assert (charts / "trends.svg").read_bytes() == sentinel


def test_bench_charts_writes_trends_alongside_suite_svgs(docs_root: Path) -> None:
    """S23-01 (happy): `bench charts` writes charts/trends.svg next to charts/<suite>.svg and overview.svg."""
    append_history_rows([ROW_A], ticket="t-1", commit="bbbbbbb", date="2026-12-12", path=docs_root / "history.csv")

    assert _bench(["charts"]) == 0

    charts = docs_root / "charts"
    assert (charts / "trends.svg").is_file()
    assert (charts / "02-match.svg").is_file()
    assert (charts / "overview.svg").is_file()
    assert "02-match" in (charts / "trends.svg").read_text(encoding="utf-8")


def test_bench_all_update_docs_idempotent_trends(docs_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S23-04 (happy): two offline `bench all --update-docs` runs, no --ticket: trends.svg and history.csv unchanged."""
    _fake_suites(monkeypatch)
    monkeypatch.setattr(runner, "_render_charts", lambda args: 0)

    assert _bench(["all", "--update-docs"]) == 0
    first_trends = (docs_root / "charts" / "trends.svg").read_bytes()
    first_history = (docs_root / "history.csv").read_bytes() if (docs_root / "history.csv").exists() else b""

    assert _bench(["all", "--update-docs"]) == 0
    assert (docs_root / "charts" / "trends.svg").read_bytes() == first_trends
    second_history = (docs_root / "history.csv").read_bytes() if (docs_root / "history.csv").exists() else b""
    assert second_history == first_history
