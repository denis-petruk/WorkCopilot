"""03-tailor benchmark: document-gate cases and hard-flag metrics (stage 30)."""

from __future__ import annotations

import json

import pytest

from job_automation.benchmarks.tailor import CASES_ROOT, run_benchmark, summarize

_GATE_IDS = {
    "tuning": {
        "tune-gate-wrong-employer": "revised",
        "tune-gate-gap-run1": "revised",
        "tune-gate-letter-218": "revised",
        "tune-gate-coop-until-december": "revised",
        "tune-gate-neutral-rather-than": "passed",
    },
    "held-out": {
        "held-gate-gap-paraphrase": "revised",
        "held-gate-survives-parks": "parked",
        "held-gate-project-names-employer": "passed",
        "held-gate-date-in-range": "passed",
        "s40-letter-165-flag": "revised",
        "s40-hybrid-unconfirmed": "revised",
    },
}


@pytest.mark.parametrize("split", ["tuning", "held-out"])
def test_tailor_bench_gate_cases_match_expect_gate(split: str) -> None:
    """S30-04"""
    data = json.loads((CASES_ROOT / split / "cases-v1.json").read_text(encoding="utf-8"))
    declared = {c["case_id"]: c["expected"]["expect_gate"] for c in data["cases"] if "expect_gate" in c["expected"]}
    assert declared == _GATE_IDS[split]
    results = {r.case_id: r for r in run_benchmark(split)}
    for case_id, outcome in declared.items():
        r = results[case_id]
        assert r.gate_outcome == outcome and r.gate_ok, case_id
        assert r.calls_ok and r.handoff_ok, case_id
    assert all(results[c].calls == 2 for c, o in declared.items() if o == "parked")


@pytest.mark.parametrize("split", ["tuning", "held-out"])
def test_tailor_bench_hard_flag_metrics(split: str) -> None:
    """S30-08"""
    results = run_benchmark(split)
    metrics = summarize(results)
    assert metrics["hard_flag_recall"] == 1.0
    assert metrics["false_hard_flag_rate"] == 0.0
    assert metrics["max_calls_per_posting"] <= 2
    assert any(r.expect_hard_flags for r in results)
    # a metric that sees a missed flag and a false flag is not vacuous
    import dataclasses

    missed = [dataclasses.replace(results[0], expect_hard_flags=("gap_admission",), hard_flags=())]
    assert summarize(missed)["hard_flag_recall"] == 0.0
    false = [dataclasses.replace(results[0], expect_hard_flags=(), hard_flags=("gap_admission",))]
    assert summarize(false)["false_hard_flag_rate"] > 0.0


@pytest.mark.parametrize("split", ["tuning", "held-out"])
def test_tailor_bench_existing_gates_unchanged(split: str) -> None:
    """S30-08"""
    from job_automation.benchmarks.runner import STAGES

    results = run_benchmark(split)
    metrics = summarize(results)
    assert [r.case_id for r in results if not (r.calls_ok and r.handoff_ok and r.untouched_ok and r.render_ok)] == []
    assert metrics["unsupported_claim_rate"] == 0.0 and metrics["invented_detected"] == 1.0
    assert metrics["calls_within_budget"] == 1.0 and metrics["untouched_bytes"] == 1.0
    assert metrics["letter_in_range"] == 1.0 or split == "tuning"
    if split == "held-out":
        assert STAGES["03-tailor"][5](metrics) is True


_GOOD = {
    "brief_recall": 1.0, "bullets_kept": 1.0,
    "hard_flag_recall": 1.0, "false_hard_flag_rate": 0.0, "max_calls_per_posting": 2.0,
}  # fmt: skip


@pytest.mark.parametrize(
    ("metric", "bad"),
    [("hard_flag_recall", 0.5), ("false_hard_flag_rate", 0.1), ("max_calls_per_posting", 3.0)],
)
def test_tailor_gate_floors_fail_on_regression(metric: str, bad: float) -> None:
    """S30-08"""
    from job_automation.benchmarks.runner import meets

    assert meets("03-tailor", dict(_GOOD)) is True
    assert meets("03-tailor", {**_GOOD, metric: bad}) is False


_S35_NEW_TUNING = ("status-expected-degree-line", "status-completed-coursework")


def test_s35_03_expected_degree_cases_raise_no_status_mismatch() -> None:
    """S35-03 happy (D10): the new expected-degree cases raise no status_mismatch; the held-out pin stays flagged."""
    results = {r.case_id: r for r in run_benchmark("tuning")}
    for case_id in _S35_NEW_TUNING:
        assert "status_mismatch" not in results[case_id].hard_flags, case_id
        assert results[case_id].calls_ok and results[case_id].handoff_ok, case_id
    held = json.loads((CASES_ROOT / "held-out" / "cases-v1.json").read_text(encoding="utf-8"))
    pinned = [c["case_id"] for c in held["cases"] if "status_mismatch" in c["expected"].get("expect_hard_flags", [])]
    held_results = {r.case_id: r for r in run_benchmark("held-out")}
    assert pinned and all("status_mismatch" in held_results[c].hard_flags for c in pinned)
