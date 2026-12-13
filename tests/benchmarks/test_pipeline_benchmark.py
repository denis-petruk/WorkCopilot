"""Stage 11 benchmark runs offline and its pass rule rejects a wrong route."""

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path

import pytest

from job_automation.benchmarks import pipeline as pipeline_benchmark
from job_automation.benchmarks.pipeline import CASES_ROOT, SPLITS, _drive, passes, run_benchmark, summarize
from job_automation.entrypoints import app
from job_automation.jobs.domain.policies import RANK_SCHEME, RANK_SCHEMES


def test_run_suite_background_uses_fixed_date() -> None:  # S28-07, G4 determinism (RF-1)
    from job_automation.benchmarks import run as run_suite
    from job_automation.candidate.domain.models import Candidate, Employment, Position
    from job_automation.skills.domain.resolver import total_experience_months

    candidate = Candidate(
        candidate_id="cand-fixed-date",
        employment=[
            Employment(
                employment_id="emp-fixed",
                company="Harbor Tools",
                positions=[Position(position_id="pos-f1", title="Developer", start_date="2025-01", is_current=True)],
            )
        ],
    )
    expected = total_experience_months(candidate, reference_date=run_suite._TODAY)
    assert run_suite._background(candidate)().total_months == expected


def test_pipeline_benchmark_passes_offline(capsys: pytest.CaptureFixture[str]) -> None:  # S11-01..S11-09
    assert app.main(["bench", "11-pipeline"]) == 0
    assert capsys.readouterr().out.rstrip().endswith("PASS")
    held = summarize(run_benchmark("held-out"))
    assert held["max_calls_per_posting"] <= 2 and held["jobspy_requests_per_run"] == 1


def test_wrong_expected_route_fails_the_pass_rule(tmp_path: Path) -> None:
    shutil.copytree(CASES_ROOT, tmp_path / "cases")
    path = tmp_path / "cases" / "held-out" / "cases-v1.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["cases"][0]["outcomes"] = ["tailored"]
    path.write_text(json.dumps(data), encoding="utf-8")
    held = summarize(run_benchmark("held-out", tmp_path / "cases"))
    assert held["route_accuracy"] < 1.0 and not passes(held)


def test_pipeline_benchmark_reports_p50(capsys: pytest.CaptureFixture[str]) -> None:  # GATE-01
    held = summarize(run_benchmark("held-out"))
    recorded = json.loads((CASES_ROOT / "baseline.json").read_text(encoding="utf-8"))["p50_ms"]
    assert held["baseline_p50_ms"] == round(recorded, 2) > 0 and held["p50_ms"] > 0
    assert app.main(["bench", "11-pipeline"]) == 0
    assert "baseline p50 ms" in capsys.readouterr().out


@pytest.mark.parametrize("content", [None, "not json", '{"p50_ms": "slow"}', "{}"])
def test_baseline_missing_is_not_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: str | None
) -> None:  # GATE-01
    path = tmp_path / "baseline.json"
    if content is not None:
        path.write_text(content, encoding="utf-8")
    monkeypatch.setattr(pipeline_benchmark, "BASELINE", path)
    held = summarize(run_benchmark("held-out"))
    assert held["baseline_p50_ms"] == 0.0 and passes(held)


_FROZEN_HELD_OUT = (
    "no-jd-page", "login-wall", "missing-sections", "dense-jd", "applied", "extraction-invalid", "s11-09-run",
    "unlabeled-requirement", "unlabeled-benefits-only", "long-keyword-chunks", "unlabeled-only-requirement",
    "preferred-heavy-kept", "cache-hit-rerun",
)  # fmt: skip


def test_existing_cases_calls_unchanged() -> None:  # S28-07, D13
    rows = [r for r in run_benchmark("held-out") if r["case_id"] in _FROZEN_HELD_OUT]
    assert [r["case_id"] for r in rows] == list(_FROZEN_HELD_OUT)
    assert summarize(rows)["calls_per_posting"] == 0.9048


def test_match_checks_count_toward_route(tmp_path: Path) -> None:  # S28-04 (failure path)
    shutil.copytree(CASES_ROOT, tmp_path / "cases")
    path = tmp_path / "cases" / "held-out" / "cases-v1.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    case = next(c for c in data["cases"] if c["id"] == "dense-jd")
    case["postings"][0]["match"] = {"years.status": "bogus-status"}
    path.write_text(json.dumps(data), encoding="utf-8")
    rows = run_benchmark("held-out", tmp_path / "cases")
    assert next(r for r in rows if r["case_id"] == "dense-jd")["route"] is False


def test_rank_accuracy_without_rank_case_is_zero() -> None:  # S28-07
    rows = [r for r in run_benchmark("held-out") if r["rank"] is None]
    assert rows and all("rank" in r for r in rows)
    assert summarize(rows)["rank_accuracy"] == 0.0


_SCHEME_TABLE = {"W0": 0.6, "W1": 0.6, "W2": 0.8, "W3": 1.0, "W4": 1.0}


@pytest.mark.parametrize("split", ["tuning", "held-out"])
def test_rank_scheme_comparison(split: str) -> None:  # S28-06, design.md#benchmark
    assert RANK_SCHEME.name == "W3"
    got = {n: summarize(run_benchmark(split, scheme=s))["rank_accuracy"] for n, s in RANK_SCHEMES.items()}
    assert got == _SCHEME_TABLE


@pytest.mark.parametrize("split", SPLITS)
def test_matched_never_in_missing_bench(split: str) -> None:  # S28-04
    data = json.loads((CASES_ROOT / split / "cases-v1.json").read_text(encoding="utf-8"))
    seen = 0
    for case in data["cases"]:
        _, files = asyncio.run(_drive(case))
        for (_, name), match in files.items():
            if name != "match.json":
                continue
            seen += 1
            for importance in ("required", "preferred"):
                held = {m["label"] for m in match["matched"] if m["importance"] == importance}
                short = {m["label"] for m in match["missing"] if m["importance"] == importance}
                assert not held & short
    assert seen


def test_new_rank_cases_in_both_splits() -> None:  # S28-06, orchestrator decision [S10]
    for split in SPLITS:
        assert sum(r["rank"] is not None for r in run_benchmark(split)) >= 5


def test_docs_close_p02_with_w3_and_link_design() -> None:  # S28-06 docs check
    docs = Path(__file__).resolve().parents[2] / "docs"
    lines = (docs / "decisions.md").read_text(encoding="utf-8").splitlines()
    p02 = next(line for line in lines if line.startswith("| `P02`"))
    assert "closed" in p02 and "W3" in p02
    assert "docs/features/stage-28-match-groups/design.md" in p02
    assert "unchecked" not in (docs / "workflow.md").read_text(encoding="utf-8")


def test_docs_stage28_known_issues_and_persistence_consistent() -> None:  # S28-04 docs consistency
    docs = Path(__file__).resolve().parents[2] / "docs"
    rows = {
        line.split("|")[1].strip(): line
        for line in (docs / "known-issues.md").read_text(encoding="utf-8").splitlines()
        if line.startswith("| F")
    }
    for audit_id in ("F8", "F9", "F11", "F12"):
        cells = [cell.strip() for cell in rows[audit_id].split("|")]
        assert cells[4] == "fixed" and cells[5].startswith("28"), audit_id
    persistence = (docs / "persistence.md").read_text(encoding="utf-8")
    line = next(line for line in persistence.splitlines() if "`match.json`" in line and "Run outputs" in line)
    assert "`matched`" in line and "`missing`" in line and "`years`" in line and "`degree`" in line
    assert "no `unchecked` key" in line
    assert "Old run folders keep `unchecked`" in persistence
