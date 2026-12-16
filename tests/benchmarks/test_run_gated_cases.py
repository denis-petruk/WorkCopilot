"""S9: the 07-run gated cases drive the gated tailoring path, the form step API and a scripted interrupt handler."""

from __future__ import annotations

import copy
import json
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest

from job_automation.benchmarks import run as suite
from job_automation.benchmarks import runner
from job_automation.jobs.domain.models import JobLocation, MatchResult, ProviderPosting
from job_automation.orchestration import run_graph


def test_report_invariants_reject_accounting_errors() -> None:
    row = {"key": "synthetic", "status": "parked", "reason": "form:stuck_no_progress", "detail": "review"}
    report = {"postings": [row], "counts": {"parked": 1, "screened": 2, "duplicates": 1}}
    assert suite._report_invariants(report), (report["counts"], report["postings"])
    assert not suite._report_invariants({**report, "counts": {"parked": 2, "screened": 2, "duplicates": 1}})
    assert not suite._report_invariants({**report, "counts": {"parked": 1, "screened": 2, "duplicates": 0}})
    assert not suite._report_invariants({**report, "postings": [{**row, "detail": ""}]})


def test_gated_run_pages_to_quota_with_duplicates(tmp_path: Path) -> None:
    data = json.loads((suite.CASES_ROOT / "tuning" / "gated-v1.json").read_text(encoding="utf-8"))
    case = copy.deepcopy(next(item for item in data["cases"] if item["case_id"] == "s41-stuck-form"))
    original = case["postings"][0]
    def posting(number: int) -> dict[str, Any]:
        item = copy.deepcopy(original)
        item["id"] = f"s41-{number}"
        item["apply_url"] = f"https://boards.greenhouse.io/example/jobs/s41-{number}?gh_jid=s41-{number}"
        return dict(item)

    first, second, third = posting(1), posting(2), posting(3)
    case["postings"] = [first] * 10 + [first] * 10 + [second, third] + [first] * 8
    case["run_max_postings"] = 3
    case["responses"]["MODEL_EXTRACT"] *= 3
    case["responses"]["MODEL_WRITER"] *= 3
    case["interrupts"] = [{"doc_review": ["approve"] * 3}]
    result = suite.drive_gated(case, tmp_path)
    report = result["report"]
    assert report["jobspy_requests"] == 3
    assert report["loop_stop"] == "quota_met"
    assert report["counts"]["tailored"] == 3
    assert suite._report_invariants(report), (report["counts"], len(report["postings"]))


def test_gated_run_request_budget_exhausted(tmp_path: Path) -> None:
    data = json.loads((suite.CASES_ROOT / "tuning" / "gated-v1.json").read_text(encoding="utf-8"))
    case = copy.deepcopy(next(item for item in data["cases"] if item["case_id"] == "s41-stuck-form"))
    case.update(run_max_postings=3, max_requests=1)
    case["postings"] *= 10
    result = suite.drive_gated(case, tmp_path)
    report = result["report"]
    assert report["jobspy_requests"] == 1
    assert report["loop_stop"] == "requests_exhausted"
    assert suite._report_invariants(report)


def test_gated_run_hard_years_detail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data = json.loads((suite.CASES_ROOT / "tuning" / "gated-v1.json").read_text(encoding="utf-8"))
    case = copy.deepcopy(next(item for item in data["cases"] if item["case_id"] == "s41-stuck-form"))
    original = vars(run_graph)["match_job"]

    def hard_years(*args: Any) -> MatchResult:
        result = original(*args).model_copy(update={"reason": "hard_years", "detail": "required 5; actual 1"})
        return cast(MatchResult, result)

    monkeypatch.setattr(run_graph, "match_job", hard_years)
    report = suite.drive_gated(case, tmp_path)["report"]
    assert report["postings"][0]["detail"] == "required 5; actual 1"
    assert suite._report_invariants(report)


def test_gated_run_counts_inherited_country(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data = json.loads((suite.CASES_ROOT / "tuning" / "gated-v1.json").read_text(encoding="utf-8"))
    case = copy.deepcopy(next(item for item in data["cases"] if item["case_id"] == "s41-stuck-form"))
    original = suite._posting

    def located(item: dict[str, Any]) -> ProviderPosting:
        posting = original(item)
        facts = posting.facts.model_copy(update={"location": JobLocation(country_code="CA")})
        return posting.model_copy(update={"facts": facts})

    monkeypatch.setattr(suite, "_posting", located)
    result = suite.drive_gated(case, tmp_path)
    assert result["country_inherited"] == 1
    assert suite._report_invariants(result["report"])


def test_gated_run_parks_once_after_doc_and_form(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data = json.loads((suite.CASES_ROOT / "tuning" / "gated-v1.json").read_text(encoding="utf-8"))
    case = copy.deepcopy(next(item for item in data["cases"] if item["case_id"] == "s41-stuck-form"))
    case["resolve_parked"] = True
    factory = vars(suite)["gated_tailor"]

    def parked_factory(*args: Any, **kwargs: Any) -> Any:
        tailor = factory(*args, **kwargs)

        async def parked(job: Any) -> Any:
            result = await tailor(job)
            return replace(result, gate="parked", hard=("INVENTED",))

        return parked

    original_call = suite._ScriptedInterrupts.__call__

    def select_all(self: Any, payload: Any) -> Any:
        if payload["kind"] == "resolve_select":
            return {"finish": [item["job_key"] for item in payload["parked"]], "close": []}
        return original_call(self, payload)

    monkeypatch.setattr(suite, "gated_tailor", parked_factory)
    monkeypatch.setattr(suite._ScriptedInterrupts, "__call__", select_all)
    result = suite.drive_gated(case, tmp_path)
    report = result["report"]
    assert report["counts"]["parked"] == 1
    assert report["postings"][0]["reason"] == "form:stuck_no_progress"
    assert suite._report_invariants(report)


def test_run_gated_cases_pass() -> None:  # S31-01 / OQ2 / D23
    rows = [row for split in suite.SPLITS for row in suite.run_gated_benchmark(split)]
    assert rows, "the gated-v1 cases exist in both splits"
    assert all(row["route_ok"] and row["budget_ok"] for row in rows), rows
    assert runner._SCORERS["07-run"] == "07-run-v2"


_PINNED_CALLS = {
    "s41-search-eof": 0, "s41-search-error": 0,
    "s41-stuck-form": 2,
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
