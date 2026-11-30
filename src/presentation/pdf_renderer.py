"""One-page ATS PDF renderer implementing application.ports.DocumentRenderer."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

from pypdf import PdfReader
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import inch
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import (
    HRFlowable,
    ListFlowable,
    ListItem,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from application.tailoring import audit_tailoring_delta, dump_rejected_cover_letter
from domain.candidate import Candidate
from domain.job import Job
from domain.tailoring import (
    ApplicationPackage,
    CoverLetter,
    ResumeQualityReport,
    TailoredResume,
    TailoringAuditReport,
    TailoringDelta,
)

FONT_REGULAR = "Times-Roman"
FONT_BOLD = "Times-Bold"

COLOR_INK = HexColor("#1a1a1a")
COLOR_MUTED = HexColor("#555555")
COLOR_ACCENT = HexColor("#1f4e79")


class DeterministicCanvas(Canvas):
    """ReportLab canvas configured for deterministic PDF output."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs["invariant"] = 1
        super().__init__(*args, **kwargs)


def _build_styles(
    body_size: float,
    *,
    leading_mult: float = 1.24,
    section_space_before: float = 7.0,
    header_scale: float = 1.0,
) -> dict[str, ParagraphStyle]:
    leading = body_size * leading_mult
    return {
        "name": ParagraphStyle(
            "name",
            fontName=FONT_BOLD,
            fontSize=20 * header_scale,
            leading=23 * header_scale,
            textColor=COLOR_INK,
        ),
        "contact": ParagraphStyle(
            "contact",
            fontName=FONT_REGULAR,
            fontSize=9.5 * header_scale,
            leading=12 * header_scale,
            textColor=COLOR_MUTED,
        ),
        "headline": ParagraphStyle(
            "headline",
            fontName=FONT_BOLD,
            fontSize=11.5 * header_scale,
            leading=14 * header_scale,
            textColor=COLOR_ACCENT,
            spaceBefore=3 * header_scale,
        ),
        "section": ParagraphStyle(
            "section",
            fontName=FONT_BOLD,
            fontSize=11 * header_scale,
            leading=13 * header_scale,
            textColor=COLOR_ACCENT,
            spaceBefore=section_space_before,
            spaceAfter=1,
        ),
        "body": ParagraphStyle("body", fontName=FONT_REGULAR, fontSize=body_size, leading=leading, textColor=COLOR_INK),
        "letter": ParagraphStyle(
            "letter",
            fontName=FONT_REGULAR,
            fontSize=body_size + 1,
            leading=(body_size + 1) * 1.35,
            textColor=COLOR_INK,
            spaceAfter=9,
        ),
        "role": ParagraphStyle(
            "role",
            fontName=FONT_BOLD,
            fontSize=10.5 * header_scale,
            leading=13 * header_scale,
            textColor=COLOR_INK,
        ),
        "date": ParagraphStyle(
            "date",
            fontName=FONT_REGULAR,
            fontSize=10 * header_scale,
            leading=13 * header_scale,
            textColor=COLOR_MUTED,
            alignment=2,
        ),
    }


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("**", "")


def _markdown_bold(text: str) -> str:
    """Escape XML entities and convert **bold** spans into <b>bold</b>."""
    parts = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").split("**")
    return "".join(f"<b>{part}</b>" if idx % 2 else part for idx, part in enumerate(parts))


def _section_heading(title: str, style_map: dict[str, ParagraphStyle]) -> list[Any]:
    return [
        Paragraph(title.upper(), style_map["section"]),
        HRFlowable(width="100%", thickness=0.6, color=COLOR_ACCENT, spaceBefore=0, spaceAfter=3),
    ]


def _split_row(left: str, right: str, content_width: float, style_map: dict[str, ParagraphStyle]) -> Table:
    table = Table(
        [[Paragraph(left, style_map["role"]), Paragraph(right, style_map["date"])]],
        colWidths=[content_width * 0.75, content_width * 0.25],
        hAlign="LEFT",
    )
    table.setStyle(
        TableStyle(
            [(pad, (0, 0), (-1, -1), 0) for pad in ("LEFTPADDING", "RIGHTPADDING", "TOPPADDING", "BOTTOMPADDING")]
            + [("VALIGN", (0, 0), (-1, -1), "BOTTOM")]
        )
    )
    return table


def _bullet_list(items: list[str], style_map: dict[str, ParagraphStyle]) -> ListFlowable:
    return ListFlowable(
        [ListItem(Paragraph(_markdown_bold(item), style_map["body"]), leftIndent=11, value="•") for item in items],
        bulletType="bullet",
        start="•",
        leftIndent=11,
        bulletFontSize=9,
        spaceBefore=1,
    )


def _header_block(
    data: dict[str, Any], style_map: dict[str, ParagraphStyle], *, show_headline: bool = True
) -> list[Any]:
    elements: list[Any] = [
        Paragraph(_escape(data["name"]), style_map["name"]),
        Paragraph(" · ".join(_escape(item) for item in data["contact"]), style_map["contact"]),
    ]
    if show_headline and data.get("headline"):
        elements.append(Paragraph(_escape(data["headline"]), style_map["headline"]))
    return elements


def _create_document(
    path: str,
    data: dict[str, Any],
    label: str,
    *,
    side_margin: float = 0.55,
    vertical_margin: float = 0.45,
) -> tuple[SimpleDocTemplate, float]:
    margin = side_margin * inch
    doc = SimpleDocTemplate(
        path,
        pagesize=LETTER,
        leftMargin=margin,
        rightMargin=margin,
        topMargin=vertical_margin * inch,
        bottomMargin=vertical_margin * inch,
        title=f"{data['name']} – {label}",
        author=data["name"],
    )
    return doc, LETTER[0] - 2 * margin


def _build_resume(
    data: dict[str, Any],
    path: str,
    body_size: float,
    *,
    compact: bool = False,
) -> None:
    style_map = _build_styles(
        body_size,
        leading_mult=1.14 if compact else 1.24,
        section_space_before=4.0 if compact else 7.0,
        header_scale=0.88 if compact else 1.0,
    )
    doc, content_width = _create_document(
        path,
        data,
        "Resume",
        side_margin=0.42 if compact else 0.55,
        vertical_margin=0.35 if compact else 0.45,
    )
    item_gap = 1.5 if compact else 3.0
    story = _header_block(data, style_map)

    if data.get("summary"):
        story += _section_heading("Summary", style_map)
        story.append(Paragraph(_markdown_bold(data["summary"]), style_map["body"]))
    if data.get("skills"):
        story += _section_heading("Skills", style_map)
        story += [
            Paragraph(
                f"<b>{_escape(group)}:</b> {_escape(items)}" if group else _escape(items),
                style_map["body"],
            )
            for group, items in data["skills"]
            if items
        ]
    if data.get("experience"):
        story += _section_heading("Experience", style_map)
        for role in data["experience"]:
            story.append(Spacer(1, item_gap))
            location = f" · {_escape(role['location'])}" if role.get("location") else ""
            story.append(
                _split_row(
                    f"{_escape(role['title'])} · {_escape(role['company'])}{location}",
                    _escape(role["dates"]),
                    content_width,
                    style_map,
                )
            )
            story.append(_bullet_list(role["bullets"], style_map))
    if data.get("projects"):
        story += _section_heading("Projects", style_map)
        for project in data["projects"]:
            story.append(Spacer(1, item_gap))
            stack = f" — {_escape(project['stack'])}" if project.get("stack") else ""
            link = f" · <font color='#1f4e79'>{_escape(project['link'])}</font>" if project.get("link") else ""
            story.append(
                Paragraph(
                    f"<b>{_escape(project['name'])}</b>{stack}{link}",
                    style_map["body"],
                )
            )
            story.append(_bullet_list(project["bullets"], style_map))
    if data.get("certifications"):
        story += _section_heading("Certifications", style_map) + [
            Paragraph(_escape(cert), style_map["body"]) for cert in data["certifications"]
        ]
    if data.get("education"):
        story += _section_heading("Education", style_map)
        for edu in data["education"]:
            story.append(
                _split_row(
                    f"{_escape(edu['degree'])}<font name='{FONT_REGULAR}'> · {_escape(edu['school'])}</font>",
                    _escape(edu["dates"]),
                    content_width,
                    style_map,
                )
            )

    doc.build(story, canvasmaker=DeterministicCanvas)


def _build_letter(data: dict[str, Any], path: str, body_size: float, *, compact: bool = False) -> None:
    style_map = _build_styles(
        body_size,
        leading_mult=1.18 if compact else 1.24,
        header_scale=0.92 if compact else 1.0,
    )
    doc, _ = _create_document(
        path,
        data,
        "Cover Letter",
        side_margin=0.45 if compact else 0.55,
        vertical_margin=0.38 if compact else 0.45,
    )
    story = _header_block(data, style_map, show_headline=False)
    story += [HRFlowable(width="100%", thickness=0.6, color=COLOR_ACCENT, spaceBefore=4, spaceAfter=14)]
    story += [Paragraph(_escape(data["date"]), style_map["letter"])]
    story += [Paragraph(f"<b>{_escape(data['company'])}</b> · {_escape(data['role'])}", style_map["letter"])]
    if data.get("greeting"):
        story += [Paragraph(_escape(data["greeting"]), style_map["letter"])]
    story += [Paragraph(_markdown_bold(paragraph), style_map["letter"]) for paragraph in data["paragraphs"]]
    if data.get("signoff"):
        story += [Paragraph(f"{_escape(data['signoff'])}<br/>{_escape(data['name'])}", style_map["letter"])]
    doc.build(story, canvasmaker=DeterministicCanvas)


def _page_count(path: str | Path) -> int:
    return len(PdfReader(str(path)).pages)


def verify_pdf_parseable(path: Path | str, required_terms: Sequence[str] = ()) -> str:
    """Verify the rendered PDF extracts readable text and contains critical fields for ATS parsers."""
    reader = PdfReader(str(path))
    extracted = "\n".join((page.extract_text() or "") for page in reader.pages).strip()
    if not extracted:
        raise ValueError(f"Rendered PDF contains no extractable text: {path}")
    low = " ".join(extracted.split()).casefold()
    missing = [
        term
        for term in required_terms
        if term and " ".join(term.replace("**", "").split()).casefold() not in low
    ]
    if missing:
        raise ValueError(f"Rendered PDF failed ATS parseability check; missing fields: {', '.join(missing)}")
    return extracted


def _trim_resume_once(trimmed: dict[str, Any]) -> bool:
    """Remove one lowest-priority bullet or trailing secondary entry to fit onto 1 page."""
    for proj in reversed(trimmed["projects"]):
        if len(proj["bullets"]) > 1:
            proj["bullets"].pop()
            return True
    for role in reversed(trimmed["experience"]):
        if len(role["bullets"]) > 1:
            role["bullets"].pop()
            return True
    if trimmed["projects"]:
        trimmed["projects"].pop()
        return True
    if len(trimmed["experience"]) > 1:
        trimmed["experience"].pop()
        return True
    if trimmed["certifications"]:
        trimmed["certifications"].pop()
        return True
    return False


class ReportLabPdfRenderer:
    """Renders tailored résumés and cover letters to deterministic, ATS-parseable one-page PDFs."""

    def render(
        self,
        kind: Literal["resume", "letter"],
        data: dict[str, Any],
        output_path: Path | str,
    ) -> Path:
        if kind not in ("resume", "letter"):
            raise ValueError("Document kind must be 'resume' or 'letter'")

        target = Path(output_path)
        target.parent.mkdir(parents=True, exist_ok=True)

        builder = _build_resume if kind == "resume" else _build_letter
        fd, temp_path = tempfile.mkstemp(prefix=".render-", suffix=".pdf", dir=target.parent)
        os.close(fd)
        try:
            attempts: list[tuple[float, bool]] = [(s, False) for s in (10.0, 9.75, 9.5, 9.25, 9.0, 8.75, 8.5)]
            attempts.extend((s, True) for s in (8.5, 8.25, 8.0, 7.75))

            def _try_finalize(candidate_data: dict[str, Any]) -> Path | None:
                for font_size, compact in attempts:
                    builder(candidate_data, temp_path, font_size, compact=compact)
                    if _page_count(temp_path) == 1:
                        required = [candidate_data.get("name", "")]
                        if kind == "resume" and candidate_data.get("headline"):
                            required.append(candidate_data["headline"])
                        if kind == "letter" and candidate_data.get("company"):
                            required.append(candidate_data["company"])
                        verify_pdf_parseable(temp_path, required)
                        os.chmod(temp_path, 0o644)
                        os.replace(temp_path, target)
                        return target
                return None

            rendered = _try_finalize(data)
            if rendered is not None:
                return rendered

            if kind == "resume":
                trimmed = {
                    **data,
                    "experience": [
                        dict(role, bullets=list(role.get("bullets", [])))
                        for role in data.get("experience", [])
                    ],
                    "projects": [
                        dict(proj, bullets=list(proj.get("bullets", [])))
                        for proj in data.get("projects", [])
                    ],
                    "certifications": list(data.get("certifications", [])),
                }
                while _trim_resume_once(trimmed):
                    builder(trimmed, temp_path, 7.75, compact=True)
                    if _page_count(temp_path) == 1:
                        required = [trimmed.get("name", "")]
                        if trimmed.get("headline"):
                            required.append(trimmed["headline"])
                        verify_pdf_parseable(temp_path, required)
                        os.chmod(temp_path, 0o644)
                        os.replace(temp_path, target)
                        return target

            raise ValueError(f"{kind} exceeds one page; shorten the document and rebuild.")
        finally:
            if os.path.exists(temp_path):
                os.unlink(temp_path)

    def render_package(
        self,
        *,
        candidate: Candidate,
        job: Job,
        delta: TailoringDelta,
        output_dir: Path,
        letter: CoverLetter | None = None,
        warnings: Sequence[str] = (),
    ) -> ApplicationPackage:
        """Audit `delta`, render the 1-page résumé, and render `letter` only when a valid draft exists."""
        if ".." in Path(output_dir).parts:
            raise ValueError(f"Unsafe output_dir containing parent traversal: {output_dir}")
        target_dir = Path(output_dir).resolve()

        rule_results, errors = audit_tailoring_delta(delta, candidate, job)
        if errors or not rule_results or not all(rule_results.values()):
            raise ValueError(f"Tailoring audit failed: {'; '.join(errors)}")

        resume = TailoredResume(
            headline=job.title,
            summary=delta.summary,
            skills=delta.supported_skills,
            experience_bullets=delta.experience_bullets,
            project_bullets=delta.project_bullets,
        )
        package_warnings = list(warnings)

        existed_before = target_dir.exists()
        target_dir.mkdir(parents=True, exist_ok=True)
        try:
            resume_pdf = self.render(
                "resume",
                resume.to_render_dict(candidate, matched_skills=delta.supported_skills),
                target_dir / "resume.pdf",
            )
        except Exception:
            if not existed_before and target_dir.is_dir() and not any(target_dir.iterdir()):
                target_dir.rmdir()
            raise

        cover_letter_pdf: Path | None = None
        if letter is not None:
            cover_letter_pdf = self._render_optional_letter(letter, candidate, job, target_dir, package_warnings)

        resume_pages = _page_count(resume_pdf)
        if resume_pages != 1:
            raise ValueError(f"Rendered resume must be 1 page (got {resume_pages}).")
        rule_results = {**rule_results, "resume_one_page": resume_pages == 1}
        if cover_letter_pdf is not None:
            # `render()` refuses multi-page output, so a rendered letter is one page by construction.
            rule_results["cover_one_page"] = True

        audit = TailoringAuditReport(
            rule_results=rule_results,
            page_count=1,
            passed=True,
        )
        quality = ResumeQualityReport.evaluate(
            candidate=candidate,
            job=job,
            delta=delta,
            letter=letter if cover_letter_pdf is not None else None,
            pdf_text=verify_pdf_parseable(resume_pdf),
            page_count=resume_pages,
        )
        return ApplicationPackage(
            resume_pdf=resume_pdf,
            cover_letter_pdf=cover_letter_pdf,
            audit=audit,
            quality=quality,
            warnings=package_warnings,
        )

    def _render_optional_letter(
        self,
        letter: CoverLetter,
        candidate: Candidate,
        job: Job,
        target_dir: Path,
        package_warnings: list[str],
    ) -> Path | None:
        """Render the cover letter, degrading to a warning (and a dumped draft) on failure."""
        try:
            return self.render(
                "letter",
                letter.to_render_dict(candidate, job),
                target_dir / "cover_letter.pdf",
            )
        except Exception as exc:
            dump_rejected_cover_letter(
                target_dir,
                errors=[f"Cover letter render failed: {exc}"],
                draft=letter.model_dump(),
            )
            package_warnings.append(f"Cover letter skipped: could not render a 1-page letter ({exc})")
            return None
