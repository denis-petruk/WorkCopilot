"""The final review gate: a revision limit never opens the form."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from job_automation.benchmarks.run import CASES_ROOT, drive

_RUN: dict[str, Any] = json.loads((CASES_ROOT / "tuning" / "cases-v2.json").read_text(encoding="utf-8"))


def _run_case(case_id: str) -> dict[str, Any]:
    return copy.deepcopy(next(c for c in _RUN["cases"] if c["case_id"] == case_id))


def test_revision_limit_never_opens_the_form(tmp_path: Path) -> None:
    """S09-01: four letter revisions cap the review; no page is opened and nothing is submitted."""
    case = _run_case("t-eligible-final-review")
    case["inputs"] = [*["l", "shorter"] * 4, "y"]  # the trailing "y" would submit if the gate leaked
    report, prompts = drive(case, tmp_path)
    assert report["outcomes"] == ["parked:revision_limit"] and report["calls"]["MODEL_FORM"] == 0
    assert not any(p.startswith("[y]es submit") for p in prompts)
