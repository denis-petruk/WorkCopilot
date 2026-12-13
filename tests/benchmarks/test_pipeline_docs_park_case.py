"""S10: the 11-pipeline bench parks a document-gate posting before the form (S30-04, S30-08)."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from job_automation.benchmarks.pipeline import CASES_ROOT, _drive, run_benchmark, summarize


def _docs_park_case() -> dict[str, Any]:
    data = json.loads((CASES_ROOT / "tuning" / "cases-v1.json").read_text(encoding="utf-8"))
    return next(case for case in data["cases"] if case["id"] == "docs-park")


def test_pipeline_bench_docs_park_skips_form() -> None:  # S30-04
    log: list[tuple[str, Any]] = []
    report, _ = asyncio.run(_drive(_docs_park_case(), log=log))
    assert len(report.postings) == 1
    outcome = report.postings[0]
    assert outcome.gate == "parked" and outcome.last_step == "form"
    assert report.form_status == "parked" and report.form_reasons == ("DOCS:gap_admission",)
    assert [name for name, _ in log] == []  # 0 form calls, 0 record calls


def test_pipeline_bench_route_accuracy_one() -> None:  # S30-08
    rows = {r["case_id"]: r for r in run_benchmark("tuning")}
    assert rows["docs-park"]["route"] is True
    assert summarize(run_benchmark("tuning"))["route_accuracy"] == 1.0
