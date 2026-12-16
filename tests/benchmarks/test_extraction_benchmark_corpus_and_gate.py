"""Stage 16 benchmark: the synthetic corpus and the offline stage plumbing (EQ-06, EQ-07)."""

from __future__ import annotations

import pytest

from job_automation.benchmarks import extraction_corpus as corpus
from job_automation.benchmarks import extraction_stage as stage
from job_automation.entrypoints import app


def test_corpus_is_large_deterministic_and_synthetic() -> None:
    built = corpus.build_corpus()
    assert len(built.postings) >= 150 and len(built.resumes) >= 50
    assert built == corpus.build_corpus() and built != corpus.build_corpus(seed=7)
    text = "\n".join(p.text for p in built.postings) + "\n".join(r.text for r in built.resumes)
    assert "@" not in text and "http" not in text  # no contact data, links or other real-looking text
    assert all(p.any_of and p.answers for p in built.postings)


def test_offline_stage_reports_every_gate_metric() -> None:
    held = stage.summarize(stage.run_benchmark("held-out"))
    for key in (
        "any_of_accuracy",
        "evidence_verbatim",
        "section_recall",
        "planned_skill_leaks",
        "resume_parsing_accuracy",
        "wire_token_reduction",
        "calls_per_item",
        "failure_rate",
        "p50_ms",
    ):
        assert key in held
    assert held["live"] == 0.0


def test_stage_passes_offline_and_standalone(capsys: pytest.CaptureFixture[str]) -> None:  # EQ-07
    assert app.main(["bench", "16-extraction"]) == 0
    assert capsys.readouterr().out.rstrip().endswith("PASS")


def test_live_gate_is_failure_rate_and_bullet_recall_only() -> None:  # EQ-06, S38-D14
    live = {"live": 1.0, "failure_rate": 0.0125, "bullet_recall": 0.9}
    assert stage.passes(live)
    assert not stage.passes(live | {"failure_rate": 0.02}) and not stage.passes(live | {"bullet_recall": 0.89})
    offline = {
        "live": 0.0,
        "any_of_accuracy": 0.95,
        "section_recall": 1.0,
        "evidence_verbatim": 1.0,
        "calls_per_item": 1.02,
        "failure_rate": 0.0,
        "planned_skill_leaks": 0.0,
        "resume_parsing_accuracy": 1.0,
        "wire_token_reduction": 0.25,
    }
    assert stage.passes(offline) and not stage.passes(offline | {"calls_per_item": 1.03})
    assert not stage.passes(offline | {"planned_skill_leaks": 1.0})
    assert not stage.passes(offline | {"resume_parsing_accuracy": 0.99})
    assert not stage.passes(offline | {"wire_token_reduction": 0.24})


def test_v8_cases_pass_in_both_splits() -> None:
    """S39-03/S39-04"""
    for split in ("tuning", "held-out"):
        metrics = stage.summarize(stage.run_benchmark(split))
        assert metrics["v8_checks"] == 1.0
        assert metrics["generic_names"] == 0.0


def test_run3_master_cv_parity_cases_pass_in_both_splits() -> None:
    """S38-01..S38-04, S38-D14"""
    for split in ("tuning", "held-out"):
        metrics = stage.summarize(stage.run_benchmark(split))
        assert metrics["planned_skill_leaks"] == 0.0
        assert metrics["resume_parsing_accuracy"] == 1.0
        assert metrics["wire_token_reduction"] >= 0.25
        assert metrics["section_recall"] == 1.0
        assert metrics["bullet_recall"] == 1.0
        assert metrics["failure_rate"] == 0.0

