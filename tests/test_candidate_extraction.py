"""Offline tests for document decoding and Candidate field-presence mapping."""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO

import pytest
from PIL import Image
from pypdf import PdfWriter
from reportlab.lib.utils import ImageReader  # type: ignore[import-untyped]
from reportlab.pdfgen.canvas import Canvas  # type: ignore[import-untyped]

from job_automation.candidate.extraction import map_extracted_resume
from job_automation.candidate.intake_contracts import ExtractedResume
from job_automation.infrastructure.documents.decoder import LocalDocumentDecoder
from job_automation.shared.errors import (
    ArtifactSizeLimitError,
    EncryptedDocumentError,
    ScannedDocumentNeedsOCRError,
    UnsupportedMediaTypeError,
)


@pytest.mark.parametrize(
    ("extra", "expected_names", "expected_present"),
    [
        pytest.param({}, [], False, id="omitted"),
        pytest.param({"languages": None}, [], False, id="explicit-unknown"),
        pytest.param({"languages": []}, [], True, id="explicit-empty"),
        pytest.param({"languages": [{"name": "English"}]}, ["English"], True, id="provided"),
    ],
)
def test_mapping_preserves_supplied_languages(
    extra: dict[str, object], expected_names: list[str], expected_present: bool,
) -> None:
    payload = ExtractedResume.model_validate({"first_name": "Test", "last_name": "Example", **extra})
    candidate = map_extracted_resume(payload)

    assert ("languages" in payload.model_fields_set) == ("languages" in extra)
    assert ("languages" in candidate.model_dump(exclude_unset=True)) == expected_present
    assert [language.name for language in candidate.languages] == expected_names


def test_mapping_leaves_missing_family_name_unset_for_review() -> None:
    candidate = map_extracted_resume(ExtractedResume(first_name="Test"))

    assert candidate.personal_info.first_name == "Test"
    assert candidate.personal_info.last_name is None
    assert "last_name" not in candidate.personal_info.model_dump(exclude_unset=True)


def test_mapping_preserves_nested_fields_and_links_entities() -> None:
    payload = ExtractedResume.model_validate({
        "experience": [
            {"company": "Synthetic Studio", "title": "Engineer", "start": "2022"},
            {
                "company": "Synthetic Studio",
                "title": "Lead Engineer",
                "start": "2024-01",
                "responsibilities": [],
                "normalized_title": None,
                "achievements": [{
                    "summary": "Reduced sample query time",
                    "outcomes": [{
                        "numeric": 20,
                        "change_type": "decrease",
                        "skill": "Python",
                        "evaluation_type": "%",
                        "process": "Improved sample query",
                    }],
                }],
                "skills": [{"name": "Python"}],
            },
        ],
        "projects": [{
            "name": "Synthetic Query Index",
            "position": {"company": "Synthetic Studio", "title": "Lead Engineer", "start": "2024-01"},
            "skills": [{"name": "python"}],
        }],
    })

    candidate = map_extracted_resume(payload)
    [employment] = candidate.employment
    first, second = employment.positions
    [project] = candidate.projects
    [skill] = candidate.skills
    assert first.start.kind == "year"
    assert second.start.kind == "year_month"
    assert "responsibilities" not in first.model_fields_set
    assert second.model_dump(exclude_unset=True)["responsibilities"] == []
    assert payload.experience and "normalized_title" in payload.experience[1].model_fields_set
    assert second.model_dump(exclude_unset=True)["normalized_title"] is None
    assert second.achievements[0].outcomes[0].numeric == 20
    assert project.position_id == second.position_id
    assert skill.position_ids == [second.position_id]
    assert skill.project_ids == [project.project_id]


def test_decoder_checks_bytes_and_media_and_returns_digest() -> None:
    data = "Synthetic résumé text\n".encode()
    decoder = LocalDocumentDecoder(max_bytes=len(data), max_pages=1)
    result = decoder.decode(data, filename="upload/synthetic.txt", media_type="text/plain")
    assert result.text == data.decode()
    assert result.sha256 == sha256(data).hexdigest()
    assert result.original_filename == "synthetic.txt"
    with pytest.raises(ArtifactSizeLimitError, match="byte_limit"):
        decoder.decode(data + b"x", filename="synthetic.txt")
    with pytest.raises(UnsupportedMediaTypeError):
        decoder.decode(data, filename="synthetic.txt", media_type="application/pdf")


@pytest.mark.parametrize(
    ("page_count", "encrypted", "error", "message"),
    [
        pytest.param(2, False, ArtifactSizeLimitError, "page_limit", id="max-pages"),
        pytest.param(1, True, EncryptedDocumentError, "encrypted_pdf", id="encrypted"),
        pytest.param(1, False, ScannedDocumentNeedsOCRError, "scanned_pdf", id="no-extractable-text"),
    ],
)
def test_decoder_rejects_pdf_before_extraction(
    page_count: int, encrypted: bool, error: type[Exception], message: str,
) -> None:
    writer = PdfWriter()
    for _ in range(page_count):
        writer.add_blank_page(width=250, height=250)
    if encrypted:
        writer.encrypt("fixture-password")
    buffer = BytesIO()
    writer.write(buffer)

    decoder = LocalDocumentDecoder(max_bytes=100_000, max_pages=1)
    with pytest.raises(error, match=message):
        decoder.decode(buffer.getvalue(), filename="synthetic.pdf")


@pytest.mark.parametrize("include_image", [False, True], ids=["blank-page", "image-only-page"])
def test_decoder_rejects_image_only_page_in_otherwise_text_pdf(include_image: bool) -> None:
    buffer = BytesIO()
    pdf = Canvas(buffer, pagesize=(250, 250))
    pdf.drawString(30, 100, "Synthetic Resume Text")
    pdf.showPage()
    if include_image:
        pdf.drawImage(ImageReader(Image.new("RGB", (5, 5), "black")), 30, 100)
    pdf.showPage()
    pdf.save()

    decoder = LocalDocumentDecoder(max_bytes=100_000, max_pages=2)
    if include_image:
        with pytest.raises(ScannedDocumentNeedsOCRError, match="scanned_pdf_page"):
            decoder.decode(buffer.getvalue(), filename="mixed.pdf")
    else:
        result = decoder.decode(buffer.getvalue(), filename="mixed.pdf")
        assert "Synthetic Resume Text" in result.text
