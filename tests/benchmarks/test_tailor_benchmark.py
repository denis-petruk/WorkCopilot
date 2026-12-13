"""The tailor benchmark stage."""

from __future__ import annotations

import pytest


@pytest.mark.parametrize("split", ["tuning", "held-out"])
def test_tailor_benchmark_passes_each_split(split: str) -> None:
    """All ACs"""
    from job_automation.benchmarks.tailor import run_benchmark, summarize

    results = run_benchmark(split)
    metrics = summarize(results)
    assert [r.case_id for r in results if not (r.calls_ok and r.handoff_ok and r.untouched_ok and r.render_ok)] == []
    assert metrics["unsupported_after_drop"] == 0.0 and metrics["unsupported_claim_rate"] == 0.0
    assert metrics["invented_detected"] == 1.0 and metrics["bullets_fact_linked"] == 1.0
    assert metrics["letter_in_range"] == 1.0 and metrics["calls_per_item"] >= 1.0
