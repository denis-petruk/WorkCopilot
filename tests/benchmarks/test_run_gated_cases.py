"""S9: the 07-run gated cases drive the gated tailoring path, the form step API and a scripted interrupt handler."""

from __future__ import annotations

from job_automation.benchmarks import run as suite
from job_automation.benchmarks import runner


def test_run_gated_cases_pass() -> None:  # S31-01 / OQ2 / D23
    rows = [row for split in suite.SPLITS for row in suite.run_gated_benchmark(split)]
    assert rows, "the gated-v1 cases exist in both splits"
    assert all(row["route_ok"] and row["budget_ok"] for row in rows), rows
    assert runner._SCORERS["07-run"] == "07-run-v2"


_PINNED_CALLS = {
    "g-gate-passed-approve": 3, "g-gate-parked-docs": 3, "g-owner-revise-approve": 4,
    "g-final-review-changes-submit": 3, "h-gate-parked-docs": 3, "h-owner-revise-approve": 4,
    "h-final-review-changes-submit": 3,
    # S8 (S35 D5): the new 07-run cases; park-then-continue drafts 4 letters (park, revise, two tailored)
    "gh-e2e-no-submit": 2, "park-then-continue": 5, "site-filter-greenhouse": 2, "site-spoofed-host": 2,
    "gh-e2e-no-submit-t": 2, "park-then-continue-t": 5, "site-filter-greenhouse-t": 2, "site-spoofed-host-t": 2,
    # S36: login/register + MCP + tool loop + open writer --no-submit cases
    "auth-login-to-form-no-submit-t": 10, "auth-register-mcp-no-submit-t": 10,
    "auth-login-to-form-no-submit-h": 10, "auth-register-mcp-no-submit-h": 10,
}  # fmt: skip


def test_gated_cases_pin_exact_calls() -> None:  # P2-F1: max_calls 5 passes even when the revise call is skipped
    import json

    for split in suite.SPLITS:
        data = json.loads((suite.CASES_ROOT / split / "gated-v1.json").read_text(encoding="utf-8"))
        rows = {row["case_id"]: row for row in suite.run_gated_benchmark(split)}
        for case in data["cases"]:
            assert case["expected"]["calls"] == _PINNED_CALLS[case["case_id"]] == rows[case["case_id"]]["calls"]


def test_bench_and_bootstrap_share_tailor_steps(monkeypatch) -> None:  # type: ignore[no-untyped-def]  # P2-F1
    from job_automation.entrypoints import bootstrap
    from job_automation.orchestration import run_graph

    assert bootstrap.gated_tailor is run_graph.gated_tailor
    assert bootstrap.owner_revise is run_graph.owner_revise
    seen: list[str] = []

    def spy(name: str):  # type: ignore[no-untyped-def]
        real = getattr(run_graph, name)

        def wrapped(*args, **kwargs):  # type: ignore[no-untyped-def]
            seen.append(name)
            return real(*args, **kwargs)

        return wrapped

    for name in ("gated_tailor", "owner_revise"):
        monkeypatch.setattr(run_graph, name, spy(name))
        monkeypatch.setattr(suite, name, spy(name), raising=False)
    suite.run_gated_benchmark("tuning")
    assert "gated_tailor" in seen and "owner_revise" in seen
