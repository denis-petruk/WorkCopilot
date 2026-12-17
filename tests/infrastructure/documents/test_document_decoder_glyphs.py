"""S38-02: PDF control glyph & PUA sanitization in LocalDocumentDecoder."""

from __future__ import annotations

import zlib
from io import BytesIO

from reportlab.pdfgen.canvas import Canvas  # type: ignore[import-untyped]

from job_automation.candidate.domain.privacy import extract_and_scrub_local_pii
from job_automation.candidate.domain.role_evidence import anchored_role_evidence
from job_automation.candidate.domain.skill_names import match_text
from job_automation.infrastructure.documents.decoder import LocalDocumentDecoder


def _build_pdf_with_lines(lines: list[str]) -> bytes:
    """Create a minimal valid single-page PDF whose text stream contains the given lines."""
    stream_ops = ["BT", "/F1 12 Tf", "72 720 Td"]
    for idx, line in enumerate(lines):
        if idx > 0:
            stream_ops.append("0 -16 Td")
        escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream_ops.append(f"({escaped}) Tj")
    stream_ops.append("ET")
    stream_bytes = "\n".join(stream_ops).encode("latin-1", errors="replace")
    compressed = zlib.compress(stream_bytes)

    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n"
        ),
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        (
            f"5 0 obj\n<< /Length {len(compressed)} /Filter /FlateDecode >>\nstream\n".encode("ascii")
            + compressed
            + b"\nendstream\nendobj\n"
        ),
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for obj in objects:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for offset in offsets[1:]:
        out.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    return bytes(out)


def test_pdf_decoder_strips_del_c0_and_pua_glyphs_and_collapses_spaces() -> None:  # S38-02
    decoder = LocalDocumentDecoder(max_bytes=1_000_000, max_pages=5)
    raw_pdf = _build_pdf_with_lines([
        "\x7f Backend & APIs:   ASP.NET Core, Entity Framework",
        "Core, RESTful APIs",
        "\x7f Architecture:  Unit/Integration Testing, CI/CD, Git/GitHub",
    ])
    decoded = decoder.decode(raw_pdf, filename="resume.pdf")
    assert "\x7f" not in decoded.text
    assert "\x00" not in decoded.text
    assert "•" not in decoded.text  # The input font declares no WinAnsi bullet mapping.
    assert "  " not in decoded.text
    assert "Backend & APIs: ASP.NET Core, Entity Framework" in decoded.text
    assert match_text("\x7f\ue001ASP.NET Core\ue002") == "asp.net core"


def test_winansi_bullet_layout_keeps_wrapped_evidence_attached_across_four_page_resume() -> None:
    out = BytesIO()
    pdf = Canvas(out)

    def page(rows: list[tuple[int, str]]) -> None:
        pdf.setFont("Helvetica", 10)
        for i, (indent, text) in enumerate(rows):
            x, y = 62 + indent, 725 - 13 * i
            if text.startswith("\177 "):
                # Emit glyph code 0177 explicitly; Unicode text APIs may encode the equivalent as 0225.
                pdf.addLiteral(f"BT /F1 10 Tf 1 0 0 1 {x} {y} Tm ({text}) Tj ET")
            else:
                pdf.drawString(x, y, text)
        pdf.showPage()

    page([
        (0, "Alex Fixture"),
        (0, "Professional Experience"),
        (0, "Developer — Valley Toy Studio"),
        (0, "2020 to 2022"),
        (0, "\177 Wrote a guide for a"),
        (12, "fictional weather tracker."),
        (0, "\177 Tested its sample data."),
        (0, "Separate unmarked prose."),
    ])
    page([
        (0, "Projects"),
        (0, "Practice Garden"),
        (0, "\177 Documented a fictional project."),
    ])
    page([
        (0, "Professional Experience"),
        (0, "Researcher — Paper Inventors"),
        (0, "2023 to 2024"),
        (0, "\177 Compared a fictional set"),
        (12, "of paper prototypes."),
        (0, "Untethered description."),
    ])
    page([
        (0, "Technical Leadership"),
        (0, "Community Coordinator"),
        (0, "A small town | 2022 to 2024"),
        (0, "\177 Organized an imaginary event."),
        (0, "Education"),
        (0, "Example College"),
    ])
    pdf.save()
    decoded = LocalDocumentDecoder(max_bytes=1_000_000, max_pages=5).decode(out.getvalue(), filename="fictional.pdf")
    llm_safe = extract_and_scrub_local_pii(decoded.text).llm_safe_text
    roles = anchored_role_evidence(llm_safe)
    assert [(r.title, r.start_date, r.end_date) for r in roles] == [
        ("Developer", "2020", "2022"), ("Researcher", "2023", "2024"),
    ]
    assert [r.highlights for r in roles] == [
        ["Wrote a guide for a fictional weather tracker.", "Tested its sample data."],
        ["Compared a fictional set of paper prototypes."],
    ]
    assert "• Documented a fictional project." in decoded.text
    assert "• Organized an imaginary event." in decoded.text
    assert "\x7f" not in decoded.text
