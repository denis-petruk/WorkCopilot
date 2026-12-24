"""One-page résumé and letter PDFs in reportlab's built-in Times family, the same bytes for the same input.

The résumé text from ``render_resume`` is the contract (``# name``, contact line, ``## section``,
``**Title**, Company (dates)``, ``- bullet``). The body size shrinks to a floor; past that the document is refused.
"""

from __future__ import annotations

import io
import re
from collections.abc import Callable
from datetime import date
from typing import Any, Final

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import HRFlowable, ListFlowable, ListItem, Paragraph, SimpleDocTemplate, Table, TableStyle

from job_automation.tailoring.domain.documents import fold

_REG, _BOLD, _ITAL = "Times-Roman", "Times-Bold", "Times-Italic"
_INK, _MUTED, _ACCENT = HexColor("#1a1a1a"), HexColor("#555555"), HexColor("#1f4e79")
_SIZES: Final = (10.5, 10.25, 10.0, 9.75, 9.5)
_ROLE = re.compile(r"^\*\*(?P<title>.+?)\*\*, (?P<company>.*) \((?P<dates>[^()]*)\)$")
_BOLD_RUN = re.compile(r"\*\*(?P<text>.+?)\*\*")
_MARGIN: Final = 0.6 * inch
_WIDTH: Final = LETTER[0] - 2 * _MARGIN - 12  # minus frame padding
_Styles = dict[str, Any]
_Sections = list[tuple[str, list[str]]]


def _esc(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _inline(text: str) -> str:
    """Escape, then turn inline **x** runs into bold markup (no raw stars reach the page)."""
    return _BOLD_RUN.sub(r"<b>\g<text></b>", _esc(text)).replace("**", "")


def _check(text: str) -> None:
    if not text.strip():
        raise ValueError("run:pdf_failed:empty")
    try:
        text.encode("cp1252")  # the built-in fonts cover WinAnsi only
    except UnicodeEncodeError:
        raise ValueError("run:pdf_failed:charset") from None


def _style(size: float, leading: float, font: str = _REG, color: Any = _INK, **extra: Any) -> Any:
    return ParagraphStyle(
        f"{font}-{size}", fontName=font, fontSize=size, leading=leading, textColor=color, **extra
    )


def _styles(size: float) -> _Styles:
    return {
        "name": _style(21, 24, _BOLD, alignment=1),
        "contact": _style(9.5, 12, color=_MUTED, alignment=1),
        "section": _style(size + 1, size + 3, _BOLD, _ACCENT, spaceBefore=6, spaceAfter=1),
        "body": _style(size, size * 1.22),
        "letter": _style(size + 0.5, (size + 0.5) * 1.35, spaceAfter=9),
        "role": _style(size + 0.5, size + 3, _BOLD),
        "date": _style(size, size + 3, _ITAL, _MUTED, alignment=2),
    }


def _rule(before: float, after: float) -> Any:
    return HRFlowable(width="100%", thickness=0.6, color=_ACCENT, spaceBefore=before, spaceAfter=after)


def _row(left: str, right: str, styles: _Styles) -> Any:
    table = Table(
        [[Paragraph(left, styles["role"]), Paragraph(right, styles["date"])]],
        colWidths=[_WIDTH * 0.72, _WIDTH * 0.28], hAlign="LEFT", spaceBefore=3,
    )  # fmt: skip
    pad = [(k, (0, 0), (-1, -1), 0) for k in ("LEFTPADDING", "RIGHTPADDING", "TOPPADDING", "BOTTOMPADDING")]
    table.setStyle(TableStyle([*pad, ("FONTNAME", (0, 0), (-1, -1), _REG), ("VALIGN", (0, 0), (-1, -1), "BOTTOM")]))
    return table


def _header(name: str, contact: str, styles: _Styles) -> list[object]:
    out: list[object] = [Paragraph(_esc(name), styles["name"])]
    if contact:
        parts = (part.strip().removeprefix("https://") for part in contact.split("|"))
        out.append(Paragraph(_esc(" · ".join(filter(None, parts))), styles["contact"]))
    return out


def _parse(text: str) -> tuple[str, str, _Sections]:
    name, contact, sections = "", "", _Sections()
    for line in map(str.strip, text.splitlines()):
        if line.startswith("## "):
            sections.append((line[3:].strip(), []))
        elif line.startswith("# ") and not name:
            name = line[2:].strip()
        elif line and sections:
            sections[-1][1].append(line)
        elif line and name and not contact:
            contact = line
    return name, contact, sections


def _line_story(line: str, styles: _Styles) -> Any:
    if line.startswith("- "):
        item = ListItem(Paragraph(_inline(line[2:].strip()), styles["body"]), leftIndent=12, value="•")
        return ListFlowable(
            [item], bulletType="bullet", start="•", leftIndent=12, bulletFontName=_REG, bulletFontSize=10
        )
    if role := _ROLE.match(line):
        return _row(f"{_inline(role['title'])} · {_inline(role['company'])}", _esc(role["dates"]), styles)
    if line.startswith("**"):  # a project: its link is short to read and opens on a click
        linked = re.sub(r"https?://(\S+)", r'<a href="\g<0>">\1</a>', _inline(line))
        return Paragraph(linked, styles["body"])
    label, sep, items = line.partition(": ")
    if sep:
        return Paragraph(f"<b>{_inline(label)}:</b> {_inline(items)}", styles["body"])
    return Paragraph(_inline(line), styles["body"])


def _fit(story: Callable[[_Styles], list[object]], title: str, author: str) -> bytes:
    """The PDF at the largest body size that fits one page."""
    for size in _SIZES:
        buffer = io.BytesIO()
        doc = SimpleDocTemplate(
            buffer, pagesize=LETTER, leftMargin=_MARGIN, rightMargin=_MARGIN, topMargin=0.5 * inch,
            bottomMargin=0.5 * inch, title=title, author=author, invariant=1, initialFontName=_REG,
        )  # fmt: skip
        doc.build(story(_styles(size)))
        if doc.page <= 1:
            return buffer.getvalue()
    raise ValueError("run:pdf_failed:too_long")


def render_resume_pdf(text: str) -> bytes:
    """Header, then each section with its rule, rows and bullets."""
    text = fold(text)
    _check(text)
    name, contact, sections = _parse(text)
    if not name or not sections:
        raise ValueError("run:pdf_failed:empty")

    def story(styles: _Styles) -> list[object]:
        out = _header(name, contact, styles)
        for title, lines in sections:
            out += [Paragraph(_esc(title.upper()), styles["section"]), _rule(0, 3)]
            out += [_line_story(line, styles) for line in lines]
        return out

    return _fit(story, f"{name} - Resume", name)


def render_letter_pdf(letter: str, resume_text: str, *, company: str, role: str, today: date) -> bytes:
    """Cover letter under the résumé's header: date, company and role, greeting, paragraphs, sign-off."""
    letter, resume_text = fold(letter), fold(resume_text)
    _check(letter)
    name, contact, _ = _parse(resume_text)
    lines = [
        f"{today:%B} {today.day}, {today.year}", f"<b>{_esc(company)}</b> · {_esc(role)}", "Dear Hiring Team,",
        *(_esc(" ".join(p.split())) for p in re.split(r"\n\s*\n", letter.strip())),
        "Sincerely," + (f"<br/>{_esc(name)}" if name else ""),
    ]  # fmt: skip

    def story(styles: _Styles) -> list[object]:
        body = (Paragraph(line, styles["letter"]) for line in lines)
        return [*_header(name, contact, styles), _rule(5, 14), *body]

    return _fit(story, f"{name} - Cover letter" if name else "Cover letter", name)
