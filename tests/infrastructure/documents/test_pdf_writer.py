"""Résumé and letter PDFs: deterministic, readable, and refused when they would not fit."""

from __future__ import annotations

import asyncio
import io
import json
import stat
from collections.abc import Awaitable
from dataclasses import replace
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from pypdf import PdfReader
from reportlab.pdfgen import canvas

from job_automation.candidate.domain.identity import owner_words, withhold_identity
from job_automation.candidate.domain.privacy import extract_and_scrub_local_pii
from job_automation.entrypoints import bootstrap
from job_automation.entrypoints.config import AppSettings
from job_automation.infrastructure.documents.decoder import LocalDocumentDecoder
from job_automation.infrastructure.documents.pdf_writer import render_letter_pdf, render_resume_pdf
from job_automation.jobs.application.pipeline import PipelinePorts, run_pipeline
from job_automation.tailoring.domain.documents import (
    Document,
    DocumentPair,
    EvidenceHeader,
    EvidencePosition,
    EvidenceProject,
    FactBullet,
    PositionBullets,
    ResumeParts,
    TailoringFacts,
    render_resume,
)
from tests.support.pipeline_fakes import _Fakes, posting

TEXT = "\n".join(
    [
        "# Pat Doe", "pat@example.com | 555-0100 | Harbor City, HC", "", "## Summary",
        "Synthetic engineer & tester.", "",
        "## Skills", "Languages: Go, SQL", "Tools: Docker", "", "## Experience",
        "**Engineer**, Harbor Tools (2020 – present)", "- Built synthetic ledgers " + "with careful testing " * 6,
        "- Cut load time by 30%", "", "## Projects", "**Ledger Lab**", "- A small ledger", "", "## Certifications",
        "Data Workshop", "", "## Education", "BSc, Computing, Harbor College",
    ]
)
LETTER = "Dear Hiring Team,\n\n" + "\n\n".join(["Synthetic letter paragraph " * 12] * 3) + "\n\nSincerely,\nPat Doe"
_TODAY = date(2026, 12, 11)



def _text(data: bytes) -> str:
    return "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(data)).pages)


def _fonts(data: bytes) -> set[str]:
    found: set[str] = set()
    for page in PdfReader(io.BytesIO(data)).pages:
        resources = cast(Any, page.get("/Resources"))
        fonts = resources.get("/Font") if resources else None
        if fonts:
            found |= {str(f.get_object()["/BaseFont"]) for f in fonts.values()}
    return found


def test_resume_pdf_is_structured_deterministic_times() -> None:
    first, second = render_resume_pdf(TEXT), render_resume_pdf(TEXT)
    assert first == second and first.startswith(b"%PDF") and len(PdfReader(io.BytesIO(first)).pages) == 1
    text = _text(first)
    for part in ("Pat Doe", "pat@example.com · 555-0100 · Harbor City, HC", "SUMMARY", "SKILLS", "Languages: Go, SQL",
                 "EXPERIENCE", "Engineer · Harbor Tools", "2020 – present", "PROJECTS", "Ledger Lab", "CERTIFICATIONS",
                 "EDUCATION", "BSc, Computing, Harbor College", "tester.",
                 "Cut load time by 30%", "A small ledger", "Data Workshop"):
        assert part in text, part
    assert "**" not in text and "## " not in text
    fonts = _fonts(first)
    assert fonts and all("Times" in f for f in fonts) and not any("Helvetica" in f for f in fonts)
    assert render_resume_pdf(TEXT + "\nExtra") != first


def test_writer_emphasis_and_blank_project_stack_render_as_grounded_text() -> None:
    facts = TailoringFacts(
        header=(), contact=EvidenceHeader(name="Pat Doe", email="pat@example.test"),
        education=("BSc, Harbor College",), skills=("Python",),
        positions=(EvidencePosition(position_id="p1", company="Harbor", title="Engineer", dates="2021",
                                    highlights=("Used Python for reporting.",)),),
        projects=(EvidenceProject(name="Ledger", highlights=("Local ledger.",), tech_stack="  "),),
    )
    parts = ResumeParts(summary="**Python** developer.", positions=(
        PositionBullets(position_id="p1", bullets=(FactBullet(fact_id="F1", text="Used **Python** for reporting."),)),
    ))
    pdf = PdfReader(io.BytesIO(render_resume_pdf(render_resume(facts, parts))))
    assert len(pdf.pages) == 1
    page = pdf.pages[0].extract_text()
    assert "**" not in page and not any(line.rstrip().endswith("·") for line in page.splitlines())
    for content in ("Pat Doe", "pat@example.test", "SUMMARY", "Python developer.", "SKILLS", "EXPERIENCE",
                    "Engineer · Harbor", "2021", "Used Python for reporting.", "PROJECTS", "Ledger", "Local ledger.",
                    "EDUCATION", "BSc, Harbor College"):
        assert content in page


def test_letter_pdf_has_header_date_company_greeting_signoff() -> None:
    data = render_letter_pdf(LETTER, TEXT, company="Harbor & Co", role="Dev", today=_TODAY)
    text = _text(data)
    assert text.startswith("Pat Doe") and "December 11, 2026" in text and "Harbor & Co · Dev" in text
    assert "Dear Hiring Team," in text and text.rstrip().endswith("Sincerely,\nPat Doe")
    assert text.count("Sincerely") == 1 and len(PdfReader(io.BytesIO(data)).pages) == 1
    bare = _text(render_letter_pdf("One short paragraph.", TEXT, company="X", role="Y", today=_TODAY))
    assert "Dear Hiring Team," in bare and "Sincerely," in bare


def test_resume_shrinks_gently_then_refuses_a_second_page() -> None:
    extra = "\n".join(f"- Extra bullet number {i} " + "word " * 12 for i in range(14))
    longer = TEXT.replace("- Cut load time by 30%", extra)
    assert len(PdfReader(io.BytesIO(render_resume_pdf(longer))).pages) == 1  # shrinks to fit
    with pytest.raises(ValueError, match="run:pdf_failed:too_long"):
        render_resume_pdf(TEXT + "\n" + "\n".join(f"- Filler {i} " + "word " * 12 for i in range(120)))


def _stacked(roles: int, bullets: int, projects: int) -> str:
    lines = ["# Pat Doe", "pat@example.com | 555-0100", "", "## Skills", "Languages: Go, SQL", "", "## Experience"]
    for r in range(roles):
        lines.append(f"**Engineer {r}**, Co{r} (20{10 + r} – 20{11 + r})")
        lines += [f"- R{r}B{b} " + "synthetic delivery detail " * 9 for b in range(bullets)]
    lines += ["", "## Projects"]
    for p in range(projects):
        lines += [f"**Project{p}**", f"- P{p}B0 small thing"]
    return "\n".join(lines)


def test_overflow_trims_lowest_bullet_to_one_page() -> None:  # BP-02
    data = render_resume_pdf(_stacked(4, 6, 2))
    text = _text(data)
    assert len(PdfReader(io.BytesIO(data)).pages) == 1
    for role in range(4):
        assert f"R{role}B5 " not in text and all(f"R{role}B{b} " in text for b in range(3))
    assert "Project1" in text and "Co3" in text


def test_tiers_apply_in_order_project_then_position() -> None:  # BP-02
    data = render_resume_pdf(_stacked(4, 7, 2))
    text = _text(data)
    assert len(PdfReader(io.BytesIO(data)).pages) == 1
    assert "R0B6 " not in text and "Project1" not in text and "Co3" not in text
    assert all(part in text for part in ("Pat Doe", "pat@example.com", "Languages: Go, SQL", "Project0", "Co2"))
    assert all(f"R{role}B{b} " in text for role in range(3) for b in range(3))


@pytest.mark.parametrize(("text", "kind"), [("  \n ", "empty"), ("# Привет\n## A\nx", "charset"), ("plain", "empty")])
def test_pdf_bad_input_raises(text: str, kind: str) -> None:
    with pytest.raises(ValueError, match=f"run:pdf_failed:{kind}"):
        render_resume_pdf(text)


# The closed WinAnsi fold, written out independently of the module table (S44E-05).
_FOLDS: dict[str, str] = {
    "\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2212": "-",
    "\u2192": "->", "\u2190": "<-", "\u2194": "<->", "\u21d2": "=>", "\u2265": ">=", "\u2264": "<=",
    **dict.fromkeys("\u2002\u2003\u2005\u2006\u2007\u2008\u2009\u200a\u202f", " "),
    **dict.fromkeys("\u200b\u2060\ufeff", ""),
}  # fmt: skip


@pytest.mark.parametrize("char", list(_FOLDS))
def test_mapped_characters_render_in_their_folded_form(char: str) -> None:
    marked, want = f"alpha{char}beta", f"alpha{_FOLDS[char]}beta"
    resume = TEXT.replace("Synthetic engineer", f"Synthetic {marked} engineer")
    letter = LETTER.replace("Dear Hiring Team,\n\n", f"Dear Hiring Team,\n\nPlain {marked} note.\n\n")
    named = TEXT.replace("# Pat Doe", f"# Pat{char}Doe")
    for data in (render_resume_pdf(resume), render_letter_pdf(letter, named, company="X", role="Y", today=_TODAY)):
        text = " ".join(_text(data).split())
        assert char not in text and want in text
    assert _text(render_letter_pdf(LETTER, named, company="X", role="Y", today=_TODAY)).startswith(
        f"Pat{_FOLDS[char]}Doe")  # the letter header comes from the folded résumé text


@pytest.mark.parametrize("render", ["resume", "letter"])
def test_unmapped_character_still_raises_charset(render: str) -> None:
    with pytest.raises(ValueError, match="run:pdf_failed:charset"):
        if render == "resume":
            render_resume_pdf(TEXT.replace("Synthetic engineer", "Synthetic \u6f22 engineer"))
        else:
            render_letter_pdf(LETTER + " \u6f22", TEXT, company="X", role="Y", today=_TODAY)


_JOB = cast(Any, SimpleNamespace(posting=SimpleNamespace(company="Harbor", title="Dev")))


def _pair(resume: str = TEXT, letter: str = LETTER) -> DocumentPair:
    return DocumentPair(
        job_id="job-1",
        resume=Document(kind="resume", revision=1, text=resume, flags=()),
        letter=Document(kind="letter", revision=1, text=letter, flags=()),
    )


def _ports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pair: DocumentPair) -> PipelinePorts:
    async def tailor(job: object, route: str) -> DocumentPair:
        return pair

    async def gated(job: object) -> SimpleNamespace:  # stub ripple for TailoringService.gated (S6 decision)
        return SimpleNamespace(  # the GateResult fields the bootstrap tailor reads (S7 ripple)
            pair=pair, outcome="passed", resume_flags=(), letter_flags=(), hard=(), gate_calls=0, raw=None
        )

    container = SimpleNamespace(service=SimpleNamespace(tailor=tailor, gated=gated))
    monkeypatch.setattr(bootstrap, "build_tailoring_container", lambda settings, database: container)
    return bootstrap.build_pipeline_ports(AppSettings(app_data_root=tmp_path), title="Dev", location="CA")


def test_run_writes_two_pdfs_and_txt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ports = _ports(tmp_path, monkeypatch, _pair())
    files = asyncio.run(_collect(ports.tailor(_JOB)))
    assert sorted(files) == ["letter.pdf", "letter.txt", "resume.pdf", "resume.txt"]
    fakes = _Fakes([posting("good")])
    fakes.ports()  # the fake port set also accepts bytes
    for name, data in files.items():
        ports.write("abc", name, data)
    folder = tmp_path / "output" / ports.run_id / "abc"
    assert sorted(p.name for p in folder.iterdir()) == sorted(files)
    assert all(stat.S_IMODE((folder / n).stat().st_mode) == 0o600 for n in files)
    assert "Synthetic letter" in _text((folder / "letter.pdf").read_bytes())
    report = asyncio.run(
        run_pipeline(replace(fakes.ports(), tailor=_bytes_tailor), max_requests=3, backoff=0.0)
    )
    key = report.postings[0].key
    assert report.documents == (f"{key}/resume.pdf", f"{key}/resume.txt")
    assert json.loads(json.dumps(report.model_dump(mode="json")))["documents"]


async def _collect(awaitable: Awaitable[Any]) -> Any:  # port type widened to Mapping | TailoredPosting (S6)
    got = await awaitable
    return getattr(got, "files", got)  # the gated tailor returns a TailoredPosting; its files are the old dict (S7)


async def _bytes_tailor(job: object) -> dict[str, str | bytes]:
    return {"resume.pdf": b"%PDF-1.4 synthetic", "resume.txt": "Synthetic"}


def test_pdf_failure_stops_run_unrecorded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ports = _ports(tmp_path, monkeypatch, _pair(resume=TEXT + "\n- filler " * 400))
    with pytest.raises(ValueError, match="run:pdf_failed:too_long"):
        asyncio.run(_collect(ports.tailor(_JOB)))
    fakes = _Fakes([posting("good")])

    async def failing(job: object) -> dict[str, str | bytes]:
        raise ValueError("run:pdf_failed:too_long")

    report = asyncio.run(run_pipeline(replace(fakes.ports(), tailor=failing), max_requests=3, backoff=0.0))
    assert (report.stopped, report.documents, fakes.recorded) == ("error", (), [])
    assert "run:pdf_failed:too_long" in report.error
    assert not [name for key, name in fakes.files if name.endswith((".txt", ".pdf")) and key]


def test_languages_get_their_own_section_only_when_confirmed() -> None:  # S25-03
    for languages in (("English (native)", "French (intermediate)"), ()):
        facts = TailoringFacts(
            header=(), education=("BSc, Computing, Harbor College",), positions=(), skills=(),
            contact=EvidenceHeader(name="Synthetic Person", city="Harbor City", region="HC"),
            spoken_languages=languages,
        )  # fmt: skip
        text = _text(render_resume_pdf(render_resume(facts, ResumeParts(summary="Summary.", positions=()))))
        assert "EDUCATION" in text and ("LANGUAGES" in text) is bool(languages)
        if languages:
            assert "English (native) · French (intermediate)" in text
            assert text.index("EDUCATION") < text.index("LANGUAGES")


_PRIVATE = ("zephyrine", "quillfeather", "alex@", "555-0147", "zq-synthetic")


def _decode(data: bytes) -> str:
    return LocalDocumentDecoder(max_bytes=10**7, max_pages=5).decode(data, filename="r.pdf").text


def _assert_header_apart(text: str) -> None:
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
    _assert_header_apart(_decode(render_resume_pdf(markdown)))


def test_a_two_column_header_is_read_cell_by_cell() -> None:
    buffer = io.BytesIO()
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
    _assert_header_apart(_decode(buffer.getvalue()))
