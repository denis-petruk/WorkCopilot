"""S35-04: an offline Greenhouse form through the real run graph, form steps and fill path; fakes for models only."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from job_automation.benchmarks import run as suite
from job_automation.benchmarks.forms import gh_full_form

_TEMPLATE = next(case for case in json.loads(
    (suite.CASES_ROOT / "tuning" / "gated-v1.json").read_text(encoding="utf-8")
)["cases"] if case["postings"])


def _case(page: str, form_responses: list[dict[str, Any]] | None = None, outcome: str = "") -> dict[str, Any]:
    """One Greenhouse posting reached through the site filter, stopped by --no-submit."""
    posting = {**_TEMPLATE["postings"][0], "pages": [page]}
    return {
        **_TEMPLATE, "case_id": "e2e-gh", "postings": [posting], "form_sites": ["greenhouse"], "no_submit": True,
        "responses": {**_TEMPLATE["responses"], "MODEL_FORM": form_responses or []},
        "interrupts": [{"doc_review": ["approve"]}],
        "expected": {"outcomes": [outcome or "cancelled:NO_SUBMIT"], "max_calls": 3},
    }  # fmt: skip


def test_run_e2e_greenhouse_fill_no_submit(tmp_path: Path) -> None:  # S35-04 (happy)
    report = suite.drive_gated(_case(gh_full_form()), tmp_path)
    assert report["outcomes"] == ["cancelled:NO_SUBMIT"]
    assert (report["reach_form"], report["missing_answers"]) == (1, 0)
    assert (report["submit_calls"], report["reserve_calls"]) == (0, 0)
    assert report["landed"] == ["greenhouse"]
    assert report["uploads"] == ["cover", "resume"]
    assert report["filled"]["co"] == "Canada" and report["filled"]["sp"] == "No" and report["filled"]["pe"] == "No"
    assert report["filled"]["fn"] == "Mina" and report["filled"]["li"].startswith("https://linkedin")
    assert report["site_accuracy"] == 1.0


def test_run_e2e_greenhouse_unanswerable_parks(tmp_path: Path) -> None:  # S35-04 (failure)
    case = _case(gh_full_form(unanswerable=True), outcome="parked:MISSING:Social security number")
    report = suite.drive_gated(case, tmp_path)
    assert report["outcomes"] == ["parked:MISSING:Social security number"]
    assert report["form_reasons"] == ["MISSING:Social security number"]  # the field label, never a value
    assert (report["submit_calls"], report["reserve_calls"]) == (0, 0)
    assert report["missing_answers"] == 1


def test_run_e2e_non_option_answer_never_filled(tmp_path: Path) -> None:  # S35-04 (failure)
    answer = [{"answers": [{"id": "hd", "value": "Carrier pigeon"}]}]
    report = suite.drive_gated(_case(gh_full_form(how_heard=True), answer, outcome="any"), tmp_path)
    assert report["non_option_fills"] == 0  # corrected to an option or dropped (stage-34 D4)
    assert report["calls"]["MODEL_FORM"] <= 1
    assert (report["submit_calls"], report["reserve_calls"]) == (0, 0)
