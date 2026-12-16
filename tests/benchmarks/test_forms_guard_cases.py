"""S41: offline form guard and structured trace benchmark coverage."""

from job_automation.benchmarks import forms


def test_form_guard_cases_pass() -> None:
    rows = {row.case_id: row for row in forms.run_benchmark("tuning")}
    ids = {"s41-accept-all", "s41-got-it", "s41-no-banner", "s41-cookie-blocked",
           "s41-bare-save", "s41-save-continue", "s41-stuck"}
    assert ids <= rows.keys()
    assert all(rows[key].route_ok and rows[key].calls == 0 and rows[key].secret_leaks == 0 for key in ids)


def test_secret_scanner_checks_structured_trace_fields() -> None:
    for key in ("ts", "workflow", "detail"):
        event = {"ts": "safe", "workflow": "form", "detail": {"reason": "safe"}}
        event[key] = {"reason": "private-token"} if key == "detail" else "private-token"
        assert forms.count_secret_leaks(["private-token"], prompts=(), traces=[event], accounts={}) == 1
