"""S40-04: skill alias dedupe in the résumé text and PDF layout (stars, dangling dot, education, certifications)."""

from __future__ import annotations

import io
from typing import Any

from pypdf import PdfReader

from job_automation.candidate.domain.models import Candidate
from job_automation.infrastructure.documents.pdf_writer import render_resume_pdf
from job_automation.tailoring.domain.documents import ResumeParts, render_resume, select_evidence


def _candidate(skill_names: list[str]) -> Candidate:
    return Candidate.model_validate(
        {
            "candidate_id": "c1",
            "intake_status": "ready",
            "personal_info": {"first_name": "Mina", "last_name": "Example", "email": "m@example.test"},
            "skills": [{"candidate_skill_id": f"s{i}", "name": n} for i, n in enumerate(skill_names)],
            "education": [{"education_id": "ed1", "institution": "Uni"}],
        }
    )


def _pdf_lines(text: str) -> list[str]:
    data = render_resume_pdf(text)
    return [ln for page in PdfReader(io.BytesIO(data)).pages for ln in (page.extract_text() or "").splitlines()]


def _pdf_text(text: str) -> str:
    return "\n".join(_pdf_lines(text))


def test_skill_alias_dedupe_azure() -> None:  # S40-04 happy
    facts = select_evidence(_candidate(["Azure", "Microsoft Azure"]), ())
    text = render_resume(facts, ResumeParts(summary="S", positions=()))
    skills_block = text.split("## Skills", 1)[1].split("\n## ", 1)[0]
    assert skills_block.count("Azure") == 1
    assert "Microsoft Azure" not in skills_block


def test_pdf_project_no_raw_stars() -> None:  # S40-04 happy
    text = "# Mina Example\n\n## Projects\n**Fix Network** · C#\n- Built a **fast** booking flow\n"
    assert "**" not in _pdf_text(text)
    assert "fast" in _pdf_text(text)


def test_render_project_name_with_stars_no_nested_bold() -> None:  # S40-04 retry: nested ** from project name
    candidate = Candidate.model_validate(
        {
            "candidate_id": "c1",
            "intake_status": "ready",
            "personal_info": {"first_name": "Mina", "last_name": "Example", "email": "m@example.test"},
            "projects": [
                {
                    "project_id": "p1",
                    "name": "**Taskbox**",
                    "description": "Kanban tool",
                    "highlights": ["Built sync engine"],
                }
            ],
        }
    )
    facts = select_evidence(candidate, ())
    text = render_resume(facts, ResumeParts(summary="S", positions=()))
    projects_block = text.split("## Projects", 1)[1]
    assert projects_block.split("\n", 2)[1] == "**Taskbox — Kanban tool**"
    assert "****" not in text
    assert "**" not in _pdf_text(text)


def test_pdf_header_no_dangling_dot() -> None:  # S40-04 happy
    contact = " | ".join(f"{'x' * 14}{i}" for i in range(1, 8))
    text = f"# Mina Example\n{contact}\n\n## Summary\nS\n"
    for line in _pdf_lines(text):
        assert not line.rstrip().endswith("·"), line


def test_pdf_education_styled_right_date() -> None:  # S40-04 happy
    text = "# Mina Example\n\n## Education\nBSc, Computing, Harbor College (2019)\n"
    data = render_resume_pdf(text)
    fonts: list[tuple[str, str]] = []

    def visit(op_text: str, _cm: object, _tm: object, font: dict[str, Any], _size: float) -> None:
        if op_text.strip():
            fonts.append((op_text.strip(), str(font.get("/BaseFont", ""))))

    for page in PdfReader(io.BytesIO(data)).pages:
        page.extract_text(visitor_text=visit)
    assert ("2019", "/Times-Italic") in fonts
    assert any("BSc, Computing" in t for t, _ in fonts)


def test_pdf_certifications_rendered() -> None:  # S40-04 happy
    text = "# Mina Example\n\n## Certifications\nAWS SAA — Amazon, May 2023\n"
    pdf = _pdf_text(text)
    assert "CERTIFICATIONS" in pdf
    assert any("AWS SAA" in ln and "May 2023" in ln for ln in pdf.splitlines())
