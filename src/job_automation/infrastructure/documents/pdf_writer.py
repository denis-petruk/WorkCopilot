"""One-page résumé and letter PDFs: structured layout in reportlab's built-in Times family, no bundled fonts.

The résumé text from ``render_resume`` is the contract (``# name``, contact line, ``## section``, ``**Title**,
Company (dates)``, ``- bullet``); it is parsed into sections and laid out. Body size shrinks gently to a floor, and a
document that still needs a second page is refused. Output is byte-for-byte reproducible for the same input.
"""

from __future__ import annotations

import io
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from itertools import groupby
from typing import Any, Final, Literal

from reportlab import rl_config  # type: ignore[import-untyped]
from reportlab.lib.colors import HexColor  # type: ignore[import-untyped]
from reportlab.lib.pagesizes import LETTER  # type: ignore[import-untyped]
from reportlab.lib.styles import ParagraphStyle  # type: ignore[import-untyped]
from reportlab.lib.units import inch  # type: ignore[import-untyped]
from reportlab.platypus import (  # type: ignore[import-untyped]
    HRFlowable,
    ListFlowable,
    ListItem,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

_REG, _BOLD, _ITAL = "Times-Roman", "Times-Bold", "Times-Italic"
_INK, _MUTED, _ACCENT = HexColor("#1a1a1a"), HexColor("#555555"), HexColor("#1f4e79")
_START, _FLOOR, _STEP = 10.5, 9.0, 0.25
_ROLE = re.compile(r"^\*\*(?P<title>.+?)\*\*, (?P<company>.*) \((?P<dates>[^()]*)\)$")
_GREETING = re.compile(r"^(dear|hello|hi)\b", re.IGNORECASE)
_SIGNOFF = re.compile(r"^(sincerely|best|regards|kind regards|best regards|thank you|thanks|yours)\b", re.IGNORECASE)
_Styles = dict[str, Any]
TrimTier = Literal["bullet", "project", "position"]
_TIERS: Final[tuple[TrimTier, ...]] = ("bullet", "project", "position")
_FONT_LOCK = threading.Lock()


@dataclass
class _Section:
    title: str
    lines: list[str] = field(default_factory=list)


def _esc(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# A closed table of typographic characters outside WinAnsi and their plain forms; no other normalization. Characters
# cp1252 already has (dashes, curly quotes, bullet, ellipsis, no-break space) stay; anything else still fails _check.
_WINANSI_FOLD: Final = str.maketrans(
    {
        "\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2212": "-",
        "\u2192": "->", "\u2190": "<-", "\u2194": "<->", "\u21d2": "=>", "\u2265": ">=", "\u2264": "<=",
        **dict.fromkeys("\u2002\u2003\u2005\u2006\u2007\u2008\u2009\u200a\u202f", " "),
        **dict.fromkeys("\u200b\u2060\ufeff", ""),
    }
)  # fmt: skip


def _fold(text: str) -> str:
    return text.translate(_WINANSI_FOLD)


def _check(text: str) -> None:
    if not text.strip():
        raise ValueError("run:pdf_failed:empty")
    try:
        text.encode("cp1252")  # the built-in fonts cover WinAnsi only
    except UnicodeEncodeError:
        raise ValueError("run:pdf_failed:charset") from None


def _styles(size: float) -> _Styles:
    return {
        "name": ParagraphStyle("name", fontName=_BOLD, fontSize=21, leading=24, textColor=_INK, alignment=1),
        "contact": ParagraphStyle("contact", fontName=_REG, fontSize=9.5, leading=12, textColor=_MUTED, alignment=1),
        "section": ParagraphStyle(
            "section", fontName=_BOLD, fontSize=size + 1, leading=size + 3, textColor=_ACCENT,
            spaceBefore=6, spaceAfter=1,
        ),  # fmt: skip
        "body": ParagraphStyle("body", fontName=_REG, fontSize=size, leading=size * 1.22, textColor=_INK),
        "letter": ParagraphStyle(
            "letter", fontName=_REG, fontSize=size + 0.5, leading=(size + 0.5) * 1.35, textColor=_INK, spaceAfter=9
        ),
        "role": ParagraphStyle("role", fontName=_BOLD, fontSize=size + 0.5, leading=size + 3, textColor=_INK),
        "date": ParagraphStyle(
            "date", fontName=_ITAL, fontSize=size, leading=size + 3, textColor=_MUTED, alignment=2
        ),
        "italic": ParagraphStyle("italic", fontName=_ITAL, fontSize=size, leading=size * 1.22, textColor=_INK),
    }


_BOLD_RUN = re.compile(r"\*\*(?P<text>.+?)\*\*")
_EDU_DATE = re.compile(r"^(?P<left>.+?) \((?P<date>[^()]*\d{4}[^()]*)\)$")
_CERT_DATE = re.compile(r"^(?P<left>.*?), (?P<date>(?:[A-Z][a-z]{2,8} )?\d{4})(?P<rest>:.*)?$")


def _inline(text: str) -> str:
    """Escape, then turn inline **x** runs into bold markup (no raw stars reach the page)."""
    return _BOLD_RUN.sub(r"<b>\g<text></b>", _esc(text))


def _row(left: str, right: str, width: float, styles: _Styles) -> Any:
    table = Table(
        [[Paragraph(left, styles["role"]), Paragraph(right, styles["date"])]],
        colWidths=[width * 0.72, width * 0.28], hAlign="LEFT",
    )  # fmt: skip
    pad = [(k, (0, 0), (-1, -1), 0) for k in ("LEFTPADDING", "RIGHTPADDING", "TOPPADDING", "BOTTOMPADDING")]
    table.setStyle(TableStyle([*pad, ("FONTNAME", (0, 0), (-1, -1), _REG), ("VALIGN", (0, 0), (-1, -1), "BOTTOM")]))
    return table


def _bullets(items: list[str], styles: _Styles, inline: bool = False) -> Any:
    render = _inline if inline else _esc
    return ListFlowable(
        [ListItem(Paragraph(render(b), styles["body"]), leftIndent=12, value="•") for b in items],
        bulletType="bullet", start="•", leftIndent=12, bulletFontName=_REG, bulletFontSize=10, spaceBefore=1,
    )  # fmt: skip


def _heading(title: str, styles: _Styles) -> list[object]:
    rule = HRFlowable(width="100%", thickness=0.6, color=_ACCENT, spaceBefore=0, spaceAfter=3)
    return [Paragraph(_esc(title.upper()), styles["section"]), rule]


def _header(name: str, contact: str, styles: _Styles) -> list[object]:
    out: list[object] = [Paragraph(_esc(name), styles["name"])]
    if contact:
        out.append(Paragraph(_esc(" · ".join(p.strip() for p in contact.split("|") if p.strip())), styles["contact"]))
    return out


def _parse(text: str) -> tuple[str, str, list[_Section]]:
    name, contact, sections = "", "", []
    for raw in text.splitlines():
        line = raw.rstrip()
        if line.startswith("## "):
            sections.append(_Section(line[3:].strip()))
        elif line.startswith("# ") and not name:
            name = line[2:].strip()
        elif sections:
            if line.strip():
                sections[-1].lines.append(line.strip())
        elif line.strip() and name and not contact:
            contact = line.strip()
    return name, contact, sections


def _fit_or_none(story: Callable[[float, float], list[object]], title: str, author: str) -> bytes | None:
    """Build at the start size, shrink by a quarter point to the floor; None if a second page is still needed."""
    margin, size = 0.6 * inch, _START
    while True:
        buffer = io.BytesIO()
        doc = SimpleDocTemplate(
            buffer, pagesize=LETTER, leftMargin=margin, rightMargin=margin, topMargin=0.5 * inch,
            bottomMargin=0.5 * inch, title=title, author=author, invariant=1,
        )  # fmt: skip
        with _FONT_LOCK:
            previous = rl_config.canvas_basefontname
            rl_config.canvas_basefontname = _REG  # reportlab otherwise lists Helvetica as the page default font
            try:
                doc.build(story(size, LETTER[0] - 2 * margin - 12))  # minus frame padding
            finally:
                rl_config.canvas_basefontname = previous
        if doc.page <= 1:
            return buffer.getvalue()
        if size - _STEP < _FLOOR:
            return None
        size -= _STEP


def _fit(story: Callable[[float, float], list[object]], title: str, author: str) -> bytes:
    data = _fit_or_none(story, title, author)
    if data is None:
        raise ValueError("run:pdf_failed:too_long")
    return data


def _blocks(lines: list[str]) -> list[list[str]]:
    blocks: list[list[str]] = []
    for line in lines:
        if line.startswith("- ") and blocks:
            blocks[-1].append(line)
        else:
            blocks.append([line])
    return blocks


def _trim(sections: tuple[_Section, ...], tier: TrimTier) -> tuple[_Section, ...]:
    """Drop one bounded slice of the lowest-value content; a pure copy that never touches the protected parts."""
    out: list[_Section] = []
    for section in sections:
        key, blocks = section.title.casefold(), _blocks(section.lines)
        if tier == "bullet" and key == "experience":
            blocks = [b[:-1] if sum(x.startswith("- ") for x in b) >= 4 else b for b in blocks]
        elif tier == "project" and key == "projects" and len(blocks) >= 2:
            blocks = blocks[:-1]
        elif tier == "position" and key == "experience" and len(blocks) >= 4:
            blocks = blocks[:-1]
        out.append(_Section(section.title, [line for b in blocks for line in b]))
    return tuple(out)


def _heading_line(line: str, styles: _Styles) -> list[object]:
    return [Spacer(1, 3), Paragraph(f"<b>{_esc(line.strip('*'))}</b>", styles["body"])]


def _line_story(key: str, line: str, width: float, styles: _Styles) -> list[object]:
    """One non-bullet line, laid out by the section it is in."""
    label, sep, items = line.partition(": ")
    if key == "skills" and sep:
        return [Paragraph(f"<b>{_esc(label)}:</b> {_esc(items)}", styles["body"])]
    if role := _ROLE.match(line):
        left = f"{_esc(role['title'])} · {_esc(role['company'])}"
        return [Spacer(1, 3), _row(left, _esc(role["dates"]), width, styles)]
    if key == "education" and (edu := _EDU_DATE.match(line)):
        return [_row(_esc(edu["left"]), _esc(edu["date"]), width, styles)]
    if key == "certifications" and (cert := _CERT_DATE.match(line)):
        return [_row(_esc(cert["left"] + (cert["rest"] or "")), _esc(cert["date"]), width, styles)]
    bold = line.startswith("**") and line.endswith("**")
    if key == "projects":
        if bold and line.count("**") == 2:
            return _heading_line(line, styles)
        return [Paragraph(_inline(line), styles["body"])]
    return _heading_line(line, styles) if bold else [Paragraph(_esc(line), styles["body"])]


def _section_story(section: _Section, width: float, styles: _Styles) -> list[object]:
    story = _heading(section.title, styles)
    key = section.title.casefold()
    if key == "summary":
        return [*story, Paragraph(_esc(" ".join(section.lines)), styles["body"])]
    for block_is_bullets, lines in groupby(section.lines, lambda line: line.startswith("- ")):
        if block_is_bullets:
            story.append(_bullets([line[2:].strip() for line in lines], styles, inline=key == "projects"))
        else:
            for line in lines:
                story += _line_story(key, line, width, styles)
    return story


def _resume_story(name: str, contact: str, sections: list[_Section], size: float, width: float) -> list[object]:
    styles = _styles(size)
    story = _header(name, contact, styles)
    for section in sections:
        story += _section_story(section, width, styles)
    return story


def render_resume_pdf(text: str, title: str = "Resume") -> bytes:
    """Structured one-page résumé: header, summary, skills, experience, projects, certifications, education."""
    text = _fold(text)
    _check(text)
    name, contact, sections = _parse(text)
    if not name or not sections:
        raise ValueError("run:pdf_failed:empty")
    kept, label = tuple(sections), f"{name} - {title}"

    def attempt(current: tuple[_Section, ...]) -> bytes | None:
        return _fit_or_none(lambda size, width: _resume_story(name, contact, list(current), size, width), label, name)

    data = attempt(kept)
    for tier in _TIERS:
        if data is not None:
            return data
        kept = _trim(kept, tier)
        data = attempt(kept)
    if data is None:
        raise ValueError("run:pdf_failed:too_long")
    return data


def render_letter_pdf(
    letter: str, resume_text: str, *, company: str, role: str, today: date, title: str = "Cover letter"
) -> bytes:
    """Cover letter under the résumé's header: date, company and role, greeting, paragraphs, sign-off."""
    letter, resume_text = _fold(letter), _fold(resume_text)
    _check(letter)
    name, contact, _ = _parse(resume_text)
    paragraphs = [" ".join(p.split()) for p in re.split(r"\n\s*\n", letter.strip()) if p.strip()]
    greeting = paragraphs.pop(0) if paragraphs and _GREETING.match(paragraphs[0]) else "Dear Hiring Team,"
    signoff = "Sincerely,"
    if paragraphs and len(paragraphs[-1]) <= 80 and _SIGNOFF.match(paragraphs[-1]):
        closing = paragraphs.pop()
        signoff = closing.split(name)[0].strip() if name and name in closing else closing
    stamp = f"{today:%B} {today.day}, {today.year}"

    def story(size: float, width: float) -> list[object]:
        styles = _styles(size)
        out = _header(name, contact, styles)
        out.append(HRFlowable(width="100%", thickness=0.6, color=_ACCENT, spaceBefore=5, spaceAfter=14))
        out += [Paragraph(_esc(stamp), styles["letter"])]
        out += [Paragraph(f"<b>{_esc(company)}</b> · {_esc(role)}", styles["letter"])]
        out += [Paragraph(_esc(greeting), styles["letter"])]
        out += [Paragraph(_esc(p), styles["letter"]) for p in paragraphs]
        out.append(Paragraph(_esc(signoff) + ("<br/>" + _esc(name) if name else ""), styles["letter"]))
        return out

    return _fit(story, f"{name} - {title}" if name else title, name)
