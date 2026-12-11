"""Tests for pandas-backed benchmark metrics export and SVG chart generation."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import pandas as pd
import pytest

from job_automation.bench import update_benchmark_docs
from job_automation.benchmarks.charts import build_metrics_frame, render_benchmark_charts

_SAMPLE_ROWS: list[tuple[str, str, float, float, str, float, bool]] = [
    ("02-match", "job-model-extract-v5", 0.8132, 1.08, "0.08", 6.55, True),
    ("03-tailor", "tailoring-draft-v2", 1.0, 1.0, "0.2222", 0.81, True),
    ("04-forms", "form-answers-v2", 1.0, 0.1053, "0.8947", 0.11, True),
    ("05-resolve", "recommend-v1", 1.0, 0.3333, "n/a", 1.54, True),
    ("07-run", "form-answers-v2", 1.0, 2.818, "0.0909", 34.08, True),
    ("11-pipeline", "job-model-extract-v5", 1.0, 0.8889, "0.4444", 0.61, True),
    ("16-extraction", "job-model-extract-v5", 1.0, 1.012, "n/a", 0.3, True),
]


def test_build_metrics_frame_returns_clean_dataframe() -> None:
    frame = build_metrics_frame(_SAMPLE_ROWS)
    assert isinstance(frame, pd.DataFrame)
    assert list(frame.columns) == [
        "stage",
        "prompt_version",
        "accuracy",
        "calls_per_item",
        "det_share",
        "p50_ms",
        "passed",
    ]
    assert len(frame) == 7
    assert list(frame["stage"]) == [row[0] for row in _SAMPLE_ROWS]
    assert frame.loc[frame["stage"] == "04-forms", "det_share"].iloc[0] == pytest.approx(0.8947)
    assert pd.isna(frame.loc[frame["stage"] == "05-resolve", "det_share"].iloc[0])
    assert bool(frame["passed"].all()) is True


def test_build_metrics_frame_rejects_empty_or_invalid_accuracy() -> None:
    with pytest.raises(ValueError, match="at least one"):
        build_metrics_frame([])
    with pytest.raises(ValueError, match="accuracy"):
        build_metrics_frame([("02-match", "v1", 1.25, 1.0, "0.1", 1.0, True)])
    with pytest.raises(ValueError, match="accuracy"):
        build_metrics_frame([("02-match", "v1", -0.01, 1.0, "0.1", 1.0, False)])


def test_render_benchmark_charts_writes_valid_svgs_and_csv(tmp_path: Path) -> None:
    artifacts = render_benchmark_charts(_SAMPLE_ROWS, tmp_path, mode="offline-recorded", stamp="2026-12-11")

    assert artifacts.csv_path == tmp_path / "metrics_latest.csv"
    assert artifacts.accuracy_chart == tmp_path / "charts" / "benchmark_accuracy_and_determinism.svg"
    assert artifacts.efficiency_chart == tmp_path / "charts" / "llm_calls_and_latency.svg"
    assert artifacts.csv_path.is_file()
    assert artifacts.accuracy_chart.is_file()
    assert artifacts.efficiency_chart.is_file()

    reloaded = pd.read_csv(artifacts.csv_path)
    assert len(reloaded) == 7
    assert list(reloaded["stage"]) == [row[0] for row in _SAMPLE_ROWS]
    assert reloaded.loc[0, "accuracy"] == pytest.approx(0.8132)

    for svg_path in (artifacts.accuracy_chart, artifacts.efficiency_chart):
        raw = svg_path.read_text(encoding="utf-8")
        root = ET.fromstring(raw)
        assert root.tag.endswith("svg")
        for stage, *_ in _SAMPLE_ROWS:
            assert stage in raw
        assert "2026-12-11" in raw


def test_render_benchmark_charts_escapes_xml_and_marks_failures(tmp_path: Path) -> None:
    rows = [
        ("02-match", "prompt<v1&beta>", 0.55, 2.5, "0.10", 12.4, False),
        ("03-tailor", "prompt-v2", 1.0, 1.0, "0.25", 0.9, True),
    ]
    artifacts = render_benchmark_charts(rows, tmp_path, mode="ollama-live", stamp="2026-12-11")
    acc_svg = artifacts.accuracy_chart.read_text(encoding="utf-8")
    eff_svg = artifacts.efficiency_chart.read_text(encoding="utf-8")
    assert ET.fromstring(acc_svg).tag.endswith("svg")
    assert ET.fromstring(eff_svg).tag.endswith("svg")
    assert "FAIL" in acc_svg
    assert "PASS" in acc_svg
    assert "1/2" in acc_svg


def test_update_benchmark_docs_embeds_charts_and_csv(tmp_path: Path) -> None:
    doc = tmp_path / "README.md"
    update_benchmark_docs(_SAMPLE_ROWS, live=False, doc_path=doc)
    text = doc.read_text(encoding="utf-8")
    assert "charts/benchmark_accuracy_and_determinism.svg" in text
    assert "charts/llm_calls_and_latency.svg" in text
    assert "metrics_latest.csv" in text
    assert (tmp_path / "charts" / "benchmark_accuracy_and_determinism.svg").is_file()
    assert (tmp_path / "charts" / "llm_calls_and_latency.svg").is_file()
    assert (tmp_path / "metrics_latest.csv").is_file()
