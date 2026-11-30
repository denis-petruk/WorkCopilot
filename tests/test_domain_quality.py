"""Phase 1-2: deterministic metric table and ResumeQualityReport evaluation."""

from __future__ import annotations

import pytest
from pydantic import ValidationError
from support.quality_fixtures import golden_candidate, golden_delta, golden_job, golden_letter, resume_text

from domain.tailoring import (
    METRIC_KEYS,
    METRIC_SPEC,
    MetricBand,
    MetricKey,
    ResumeQualityReport,
    TailoringDelta,
)


def _report(delta: TailoringDelta, *, pdf_text: str | None = None, page_count: int = 1) -> ResumeQualityReport:
    return ResumeQualityReport.evaluate(
        candidate=golden_candidate(),
        job=golden_job(),
        delta=delta,
        letter=golden_letter(),
        pdf_text=resume_text(delta) if pdf_text is None else pdf_text,
        page_count=page_count,
    )


def _value(report: ResumeQualityReport, key: MetricKey) -> float:
    return next(metric.value for metric in report.metrics if metric.key == key)


def test_metric_keys_are_canonical_and_weights_total_100() -> None:
    assert METRIC_KEYS == (
        "truthfulness",
        "evidence_coverage",
        "metric_density",
        "jd_term_coverage",
        "term_discipline",
        "ats_text_ratio",
        "cliche_free",
        "section_completeness",
    )
    assert sum(spec[1] for spec in METRIC_SPEC.values()) == 100
    assert [METRIC_SPEC[key][2] for key in METRIC_KEYS] == [True, False, False, False, False, True, True, True]


def test_metric_band_boundary_and_frozen() -> None:
    band = MetricBand(key="evidence_coverage", value=0.90, floor=0.90, passed=True, hard=False)
    assert band.passed is True
    with pytest.raises(ValidationError):
        MetricBand(key="evidence_coverage", value=0.89, floor=0.90, passed=True, hard=False)
    with pytest.raises(ValidationError):
        band.value = 0.5  # type: ignore[misc]


def test_golden_scores_100() -> None:
    report = _report(golden_delta())
    assert [metric.value for metric in report.metrics] == [1.0] * 8
    assert report.quality_score == 100
    assert report.hard_floors_passed is True
    assert report.repair_hints == []


def test_truthfulness_fabricated_number() -> None:
    delta = golden_delta()
    delta.summary += " Improved throughput 40%."
    report = _report(delta)
    assert _value(report, "truthfulness") == 0.0
    assert report.hard_floors_passed is False


def test_evidence_unbacked_bullet() -> None:
    delta = golden_delta()
    key = next(iter(delta.experience_bullets))
    delta.experience_bullets[key].append("Partnered with stakeholders on weekly planning.")
    report = _report(delta)
    assert _value(report, "evidence_coverage") == 0.75
    assert any("(soft)" in hint for hint in report.repair_hints)


def test_density_one_of_three() -> None:
    delta = golden_delta()
    key = next(iter(delta.experience_bullets))
    delta.experience_bullets[key] = [
        "Reduced picking errors by 22% using SQL audits.",
        "Maintained Excel reporting for weekly inventory reviews.",
        "Documented Excel handoffs for the operations team.",
    ]
    delta.project_bullets = {}
    report = _report(delta)
    assert _value(report, "metric_density") == 0.333


def test_jd_coverage_missing_two() -> None:
    delta = golden_delta()
    delta.summary = "SQL reporting analyst for warehouse operations."
    delta.supported_skills = ["SQL"]
    key = next(iter(delta.experience_bullets))
    delta.experience_bullets = {key: ["Reduced picking errors by 22% using SQL audits."]}
    delta.project_bullets = {}
    report = _report(delta)
    assert _value(report, "jd_term_coverage") == 0.333


def test_term_discipline_stuffed() -> None:
    delta = golden_delta()
    delta.summary = "SQL SQL SQL SQL SQL SQL SQL SQL reporting for the warehouse team."
    delta.supported_skills = ["SQL"]
    delta.experience_bullets = {next(iter(delta.experience_bullets)): ["SQL reporting automation."]}
    delta.project_bullets = {}
    report = _report(delta)
    assert _value(report, "term_discipline") == 0.30


def test_ats_truncated() -> None:
    delta = golden_delta()
    text = resume_text(delta)
    report = _report(delta, pdf_text=text[: len(text) // 2])
    assert _value(report, "ats_text_ratio") == pytest.approx(0.50, abs=0.02)
    assert report.hard_floors_passed is False


def test_cliche_phrase() -> None:
    delta = golden_delta()
    delta.summary += " A passionate analyst."
    report = _report(delta)
    assert _value(report, "cliche_free") == 0.80
    assert report.hard_floors_passed is False


def test_section_empty_skills() -> None:
    delta = golden_delta()
    delta.supported_skills = []
    report = _report(delta)
    assert _value(report, "section_completeness") == 0.80
    assert report.hard_floors_passed is False


def test_page_count_two_fails_hard_floors() -> None:
    report = _report(golden_delta(), page_count=2)
    assert all(metric.passed for metric in report.metrics)
    assert report.hard_floors_passed is False


def test_soft_floor_ships_with_hint_only() -> None:
    delta = golden_delta()
    key = next(iter(delta.experience_bullets))
    delta.experience_bullets[key] = [
        "Reduced picking errors by 22% using SQL audits.",
        "Maintained Excel reporting for weekly inventory reviews.",
        "Documented Excel handoffs for the operations team.",
    ]
    delta.project_bullets = {}
    report = _report(delta)
    assert report.hard_floors_passed is True
    assert report.quality_score == 90
    hints = [hint for hint in report.repair_hints if hint.startswith("metric_density")]
    assert hints and hints[0].endswith("(soft)")
