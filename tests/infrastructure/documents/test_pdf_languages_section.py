"""S25-03: the PDF writer renders the ## Languages section from render_resume as its own section."""

from __future__ import annotations

import io

from pypdf import PdfReader

from job_automation.infrastructure.documents.pdf_writer import render_resume_pdf
from job_automation.tailoring.domain.documents import (
    EvidenceHeader,
    ResumeParts,
    TailoringFacts,
    render_resume,
)


def _facts(languages: tuple[str, ...]) -> TailoringFacts:
    return TailoringFacts(
        header=(),
        education=("BSc, Computing, Harbor College",),
        positions=(),
        skills=(),
        contact=EvidenceHeader(name="Synthetic Person", city="Harbor City", region="HC"),
        spoken_languages=languages,
    )


def _text(data: bytes) -> str:
    return "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(data)).pages)


def test_languages_section_rendered_in_pdf() -> None:  # S25-03 happy
    text = render_resume(
        _facts(("English (native)", "French (intermediate)")), ResumeParts(summary="Synthetic summary.", positions=())
    )
    assert "## Languages\nEnglish (native) · French (intermediate)" in text
    pdf_text = _text(render_resume_pdf(text))
    assert "LANGUAGES" in pdf_text
    assert "English (native) · French (intermediate)" in pdf_text
    assert pdf_text.index("EDUCATION") < pdf_text.index("LANGUAGES")


def test_pdf_without_languages_section() -> None:  # S25-03 failure
    text = render_resume(_facts(()), ResumeParts(summary="Synthetic summary.", positions=()))
    assert "## Languages" not in text
    pdf_text = _text(render_resume_pdf(text))
    assert "LANGUAGES" not in pdf_text
    assert "EDUCATION" in pdf_text
