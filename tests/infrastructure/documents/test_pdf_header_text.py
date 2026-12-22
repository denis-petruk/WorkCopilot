"""PDF headers decode into separate lines, so name, email, phone and links can be told apart (synthetic)."""

from __future__ import annotations

from io import BytesIO

from reportlab.pdfgen import canvas  # type: ignore[import-untyped]  # no stubs

from job_automation.candidate.domain.identity import owner_words, withhold_identity
from job_automation.candidate.domain.privacy import extract_and_scrub_local_pii
from job_automation.infrastructure.documents.decoder import LocalDocumentDecoder
from job_automation.infrastructure.documents.pdf_writer import render_resume_pdf

_PRIVATE = ("zephyrine", "quillfeather", "alex@", "555-0147", "zq-synthetic")


def _decode(data: bytes) -> str:
    return LocalDocumentDecoder(max_bytes=10**7, max_pages=5).decode(data, filename="r.pdf").text


def _check(text: str) -> None:
    lines = text.splitlines()
    assert "Zephyrine Quillfeather" in lines
    local = extract_and_scrub_local_pii(text)
    assert local.email == "alex@example.test" and local.phone_number and local.phone_number.endswith("416-555-0147")
    held = withhold_identity(text, local, owner_words(text, local, owner_name="Zephyrine Quillfeather"))
    assert any(link.endswith("github.com/zq-synthetic") for link in held.links)
    for private in _PRIVATE:
        assert private not in held.text.casefold(), private
    assert "Example Corp" in held.text


def test_the_apps_own_pdf_reads_back_with_the_header_apart() -> None:
    markdown = (
        "# Zephyrine Quillfeather\n"
        "Toronto, ON | +1 416-555-0147 | alex@example.test | https://github.com/zq-synthetic\n\n"
        "## Summary\nDeveloper.\n\n## Experience\n**Developer**, Example Corp (2021 - 2024)\n- Built services\n"
    )
    _check(_decode(render_resume_pdf(markdown)))


def test_a_two_column_header_is_read_cell_by_cell() -> None:
    buffer = BytesIO()
    page = canvas.Canvas(buffer)
    page.setFont("Helvetica-Bold", 18)
    page.drawString(50, 780, "Zephyrine Quillfeather")
    page.setFont("Helvetica", 10)
    for y, cell in ((790, "alex@example.test"), (778, "+1 416-555-0147"), (766, "github.com/zq-synthetic")):
        page.drawString(380, y, cell)
    page.drawString(50, 760, "Software Developer")
    page.drawString(380, 754, "Toronto, ON")
    page.drawString(50, 720, "Experience")
    page.drawString(50, 705, "Developer, Example Corp (2021 - 2024)")
    page.save()
    _check(_decode(buffer.getvalue()))
