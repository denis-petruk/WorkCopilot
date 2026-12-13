"""Tests for pandas-backed benchmark metrics export and SVG chart generation."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from job_automation.benchmarks.charts import build_metrics_frame, export_metrics_csv
from job_automation.benchmarks.runner import update_benchmark_docs

_SAMPLE_ROWS: list[tuple[str, str, float, float, str, float, bool]] = [
    ("02-match", "job-model-extract-v5", 0.8132, 1.08, "0.08", 6.55, True),
    ("03-tailor", "tailoring-draft-v4", 1.0, 1.0, "0.1818", 8.31, True),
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


def test_export_metrics_csv_writes_summary(tmp_path: Path) -> None:
    csv_path = export_metrics_csv(_SAMPLE_ROWS, tmp_path)
    assert csv_path == tmp_path / "metrics_latest.csv"
    reloaded = pd.read_csv(csv_path)
    assert list(reloaded["stage"]) == [row[0] for row in _SAMPLE_ROWS]
    assert reloaded.loc[0, "accuracy"] == pytest.approx(0.8132)


def test_update_benchmark_docs_embeds_charts_and_csv(tmp_path: Path) -> None:
    doc = tmp_path / "README.md"
    update_benchmark_docs(_SAMPLE_ROWS, live=False, doc_path=doc)
    text = doc.read_text(encoding="utf-8")
    assert "charts/overview.svg" in text
    assert "charts/02-match.svg" in text
    assert "metrics_latest.csv" in text
    assert (tmp_path / "metrics_latest.csv").is_file()
