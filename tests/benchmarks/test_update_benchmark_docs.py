"""Benchmark docs refresh."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from job_automation.benchmarks import runner as bench
from job_automation.entrypoints import app


def test_readme_documents_trends_and_live_sweep(tmp_path: Path) -> None:
    doc = tmp_path / "README.md"
    rows: list[tuple[str, str, float, float, str, float, bool]] = [
        ("02-match", "job-model-v1", 0.96, 1.0, "0.75", 12.3, True),
    ]
    bench.update_benchmark_docs(rows, live=False, doc_path=doc)
    text = doc.read_text(encoding="utf-8")
    assert "## Trends" in text and "charts/trends.svg" in text
    assert "last 30 revisions" in text
    assert "## Live prompt sweep" in text
    assert "bench all --live --save-dir" in text
    assert "bench-sweeps" in text and "live-sweep.md" in text
    assert "never in CI" in text


def test_update_benchmark_docs_deduplicates_prompt_revisions(tmp_path: Path) -> None:
    doc = tmp_path / "README.md"
    rows: list[tuple[str, str, float, float, str, float, bool]] = [
        ("02-match", "job-model-v1", 0.96, 1.0, "0.75", 12.3, True),
    ]
    bench.update_benchmark_docs(rows, live=False, doc_path=doc)
    first = doc.read_text(encoding="utf-8")
    assert "`02-match`" in first and "`job-model-v1`" in first

    # Re-running with the same prompt version does not duplicate history rows.
    bench.update_benchmark_docs(rows, live=False, doc_path=doc)
    second = doc.read_text(encoding="utf-8")
    assert second.count("`job-model-v1`") == 2  # once in Latest Snapshot, once in History

    # Bumping prompt version appends a new history row while keeping the old one.
    rows_v2: list[tuple[str, str, float, float, str, float, bool]] = [
        ("02-match", "job-model-v2", 0.98, 1.0, "0.80", 11.0, True),
    ]
    bench.update_benchmark_docs(rows_v2, live=False, doc_path=doc)
    third = doc.read_text(encoding="utf-8")
    assert "`job-model-v2`" in third and "`job-model-v1`" in third
    assert isinstance(app.format_profile_summary(None), str) and len(app.format_profile_summary(None)) > 0
    _: Any = third
