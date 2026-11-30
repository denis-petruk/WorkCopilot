"""Phase 3: ResumeSummary bounds and the required per-package quality report."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError
from support.quality_fixtures import (
    golden_candidate,
    golden_delta,
    golden_job,
    golden_letter,
    golden_report,
    reference_created_at,
)

from domain.tailoring import ApplicationPackage, ResumeSummary, TailoringAuditReport
from presentation.pdf_renderer import ReportLabPdfRenderer


def test_resume_summary_bounds() -> None:
    summary = ResumeSummary(
        resume_id="0123456789abcdef",
        filename="resume.pdf",
        size_bytes=1,
        modified_at=reference_created_at(),
    )
    assert summary.resume_id == "0123456789abcdef"
    for resume_id in ("0123456789abcde", "0123456789abcdef0", "0123456789ABCDEF"):
        with pytest.raises(ValidationError):
            ResumeSummary(
                resume_id=resume_id,
                filename="resume.pdf",
                size_bytes=1,
                modified_at=reference_created_at(),
            )
    for size in (0, 25 * 1024 * 1024 + 1):
        with pytest.raises(ValidationError):
            ResumeSummary(
                resume_id="0123456789abcdef",
                filename="resume.pdf",
                size_bytes=size,
                modified_at=reference_created_at(),
            )


def test_application_package_requires_quality(tmp_path: Path) -> None:
    audit = TailoringAuditReport(rule_results={"one_page": True}, page_count=1, passed=True)
    with pytest.raises(ValidationError):
        ApplicationPackage(resume_pdf=tmp_path / "resume.pdf", audit=audit)  # type: ignore[call-arg]


def test_real_render_attaches_quality_and_one_page(tmp_path: Path) -> None:
    renderer = ReportLabPdfRenderer()
    package = renderer.render_package(
        candidate=golden_candidate(),
        job=golden_job(),
        delta=golden_delta(),
        letter=golden_letter(),
        output_dir=tmp_path,
    )
    ats = next(metric for metric in package.quality.metrics if metric.key == "ats_text_ratio")
    assert ats.value >= 0.98
    assert package.quality.metrics[0].key == "truthfulness"
    assert package.audit.page_count == 1
    assert package.resume_pdf.exists()


def test_letter_failure_still_attaches_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    renderer = ReportLabPdfRenderer()

    def fail_letter(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr(renderer, "_render_optional_letter", fail_letter)
    package = renderer.render_package(
        candidate=golden_candidate(),
        job=golden_job(),
        delta=golden_delta(),
        letter=golden_letter(),
        output_dir=tmp_path,
    )
    assert package.cover_letter_pdf is None
    assert package.quality.quality_score >= 0
    assert len(package.quality.metrics) == 8


# --- Phase 10: one shared repair driven by the measured report ---


class _FakeRenderer:
    def __init__(self, packages: list[ApplicationPackage]) -> None:
        self.packages = list(packages)
        self.renders = 0

    def render_package(self, **kwargs: object) -> ApplicationPackage:
        self.renders += 1
        return self.packages.pop(0)


class _FakeLLM:
    def __init__(self, responses: list[object]) -> None:
        self.responses = list(responses)
        self.calls = 0

    async def invoke(self, prompt: str, schema: type[object], **kwargs: object) -> object:
        self.calls += 1
        return self.responses.pop(0)


def _package(tmp_path: Path, *, metric: str | None = None, soft: bool = False) -> ApplicationPackage:
    from domain.tailoring import ApplicationPackage, MetricBand, ResumeQualityReport

    base = golden_report()
    if metric is not None:
        metrics = [
            MetricBand(
                key=band.key,
                value=0.0 if band.key == metric else 1.0,
                floor=band.floor,
                passed=band.key != metric,
                hard=band.hard,
            )
            for band in base.metrics
        ]
        quality = ResumeQualityReport(metrics=metrics, quality_score=75, hard_floors_passed=False)
    elif soft:
        quality = base.model_copy(update={"repair_hints": ["metric_density: 0.333 < 0.40 (soft)"]})
    else:
        quality = base
    return ApplicationPackage(
        resume_pdf=tmp_path / "resume.pdf",
        audit=TailoringAuditReport(rule_results={"one_page": True}, page_count=1, passed=True),
        quality=quality,
    )


def _tailor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, renderer: _FakeRenderer, llm: _FakeLLM
) -> ApplicationPackage:
    import application.tailoring as tailoring_module
    from domain.matching import MatchReport

    async def no_letter(*args: object, **kwargs: object) -> tuple[None, list[str]]:
        return None, []

    monkeypatch.setattr(tailoring_module, "_draft_cover_letter", no_letter)
    return __import__("asyncio").run(
        tailoring_module.tailor_application_package(
            golden_candidate(),
            golden_job(),
            MatchReport(score=90, decision="apply", matched_skills=["SQL", "Python"]),
            llm=llm,  # type: ignore[arg-type]
            renderer=renderer,  # type: ignore[arg-type]
            output_dir=tmp_path,
        )
    )


def test_quality_repair_then_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    renderer = _FakeRenderer([_package(tmp_path, metric="truthfulness"), _package(tmp_path)])
    llm = _FakeLLM([golden_delta(), golden_delta()])
    result = _tailor(tmp_path, monkeypatch, renderer, llm)
    assert renderer.renders == 2
    assert llm.calls == 2
    assert result.quality.hard_floors_passed is True


def test_second_hard_failure_raises_quality_floor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from application.tailoring import QualityFloorError

    renderer = _FakeRenderer([_package(tmp_path, metric="ats_text_ratio"), _package(tmp_path, metric="ats_text_ratio")])
    llm = _FakeLLM([golden_delta(), golden_delta()])
    with pytest.raises(QualityFloorError) as excinfo:
        _tailor(tmp_path, monkeypatch, renderer, llm)
    assert excinfo.value.metric == "ats_text_ratio"
    assert renderer.renders == 2
    assert llm.calls == 2


def test_spent_factual_repair_blocks_quality_repair(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from application.tailoring import QualityFloorError

    bad_delta = golden_delta()
    bad_delta.supported_skills = ["SQL", "Kubernetes"]
    renderer = _FakeRenderer([_package(tmp_path, metric="truthfulness")])
    llm = _FakeLLM([bad_delta, golden_delta()])
    with pytest.raises(QualityFloorError) as excinfo:
        _tailor(tmp_path, monkeypatch, renderer, llm)
    assert excinfo.value.metric == "truthfulness"
    assert renderer.renders == 1
    assert llm.calls == 2


def test_soft_hint_ships_as_warning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    renderer = _FakeRenderer([_package(tmp_path, soft=True)])
    llm = _FakeLLM([golden_delta()])
    result = _tailor(tmp_path, monkeypatch, renderer, llm)
    assert llm.calls == 1
    assert any("(soft)" in warning for warning in result.warnings)
