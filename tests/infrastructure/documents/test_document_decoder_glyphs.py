"""S38-02: PDF control glyph & PUA sanitization in LocalDocumentDecoder."""

from __future__ import annotations

import zlib

from job_automation.candidate.domain.privacy import match_text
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
    assert "\x7f" not in decoded
    assert "\x00" not in decoded
    assert "•" not in decoded
    assert "  " not in decoded
    assert "Backend & APIs: ASP.NET Core, Entity Framework" in decoded
    assert match_text("\x7f\ue001ASP.NET Core\ue002") == "asp.net core"
