"""The résumé and letter: their flags, what the writer returns, and the text a person reads."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict

from job_automation.jobs.domain.models import DomainModel
from job_automation.shared.errors import DomainError

# Under about 60 words, opening and closing included, a letter says nothing; above 400 nobody reads it.
LETTER_WORDS: Final = (60, 400)
LETTER_FACTS: Final = 2  # sentences about the work; the rewrite may be shorter, but needs these
MAX_BULLETS: Final = 4
RESUME_RENDERER_VERSION: Final[str] = "resume-render-v10"
TAILORING_VERSION: Final[str] = "tailoring-draft-v18"

GateOutcome = Literal["passed", "revised", "parked"]
# With one of these the job is skipped; a letter is written once more first.
HARD_FLAGS: Final = frozenset({"letter_length", "not_printable"})
# A closed table; what cp1252 already has (dashes, curly quotes, bullet, ellipsis) stays as it is.
_FOLDED: Final = str.maketrans(
    {
        "\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2212": "-",
        "\u2192": "->", "\u2190": "<-", "\u2194": "<->", "\u21d2": "=>", "\u2265": ">=", "\u2264": "<=",
        **dict.fromkeys("\u2002\u2003\u2005\u2006\u2007\u2008\u2009\u200a\u202f", " "),
        **dict.fromkeys("\u200b\u2060\ufeff", ""),
    }
)  # fmt: skip
_LINE_START: Final = re.compile(r"^(?:(?:#{1,6}|[-+•>])\s+)+")
LineKind = Literal["heading", "strong", "item", "text"]


class TailoringError(DomainError):
    """The candidate or posting cannot produce documents."""


class _WriterAnswer(BaseModel):
    """What the model returns; keys it adds on its own are ignored."""

    model_config = ConfigDict(extra="ignore", frozen=True)


class FactBullet(_WriterAnswer):
    fact_id: str
    text: str


class PositionBullets(_WriterAnswer):
    position_id: str
    bullets: tuple[FactBullet, ...]


class ResumeParts(_WriterAnswer):
    summary: str
    positions: tuple[PositionBullets, ...]


class Draft(_WriterAnswer):
    resume: ResumeParts
    letter: str


class Document(DomainModel):
    kind: str
    revision: int
    text: str
    flags: tuple[str, ...]
    basis: str | None = None  # the résumé review it was written from; unknown counts as outdated

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()


class DocumentPair(DomainModel):
    job_id: str
    resume: Document
    letter: Document


@dataclass(frozen=True, slots=True)
class GateResult:
    pair: DocumentPair
    outcome: GateOutcome
    gate_calls: int  # rewrites asked for: at most one per document
    raw: dict[str, object] | None  # what the writer returned, unchanged; None when a stored pair was reused

    @property
    def resume_flags(self) -> tuple[str, ...]:
        return self.pair.resume.flags

    @property
    def letter_flags(self) -> tuple[str, ...]:
        return self.pair.letter.flags

    @property
    def hard(self) -> tuple[str, ...]:
        return hard_flags((*self.resume_flags, *self.letter_flags))


def hard_flags(flags: Iterable[str]) -> tuple[str, ...]:
    return tuple(sorted(set(flags) & HARD_FLAGS))


class EvidencePosition(DomainModel):
    company: str
    title: str
    dates: str
    highlights: tuple[str, ...]
    location: str | None = None


class EvidenceProject(DomainModel):
    name: str
    highlights: tuple[str, ...]
    tagline: str = ""
    tech_stack: str = ""


class EvidenceHeader(DomainModel):
    name: str
    place: str = ""
    phone: str | None = None
    email: str | None = None
    links: tuple[str, ...] = ()


class TailoringFacts(DomainModel):
    """The confirmed facts chosen for one posting. ``contact`` is printed by code and never sent to a model."""

    contact: EvidenceHeader | None = None
    positions: tuple[EvidencePosition, ...] = ()
    skills: tuple[str, ...] = ()
    skill_lines: tuple[str, ...] = ()
    projects: tuple[EvidenceProject, ...] = ()
    certifications: tuple[str, ...] = ()
    education: tuple[str, ...] = ()
    coursework: tuple[str, ...] = ()
    summary: str = ""
    spoken_languages: tuple[str, ...] = ()


def plain(text: str) -> str:
    """One line without markup: model or profile text can neither style itself nor start a section."""
    return _LINE_START.sub("", " ".join(re.sub(r"[*`]+", "", fold(text)).split()))


def fold(text: str) -> str:
    """Typographic characters the PDF fonts lack, in their plain form."""
    return text.translate(_FOLDED)


def printable(text: str) -> bool:
    """The built-in PDF fonts cover WinAnsi only, and an invisible character can hide what a line says."""
    text = fold(text)
    try:
        text.encode("cp1252")
    except UnicodeEncodeError:
        return False
    return not any(unicodedata.category(c) in {"Cc", "Cf"} for c in text)


def written_part(text: str) -> str:
    """The sections of a rendered résumé a model wrote. The rest is the profile's and is not the model's to see."""
    sections = re.split(r"^(?=## )", text, flags=re.MULTILINE)
    return "".join(s for s in sections if s.startswith(("## Summary\n", "## Experience\n"))).strip()


def _section(title: str, rows: Sequence[str]) -> list[str]:
    return ["", f"## {title}", *rows] if rows else []


def _project_lines(project: EvidenceProject) -> list[str]:
    title = f"**{plain(project.name)}**" + (f" · {plain(project.tech_stack)}" if project.tech_stack.strip() else "")
    return [title, *(f"- {plain(line)}" for line in project.highlights or (project.tagline,) if line)]


def render_resume(evidence: TailoringFacts, summary: str, bullets: Sequence[Sequence[str]]) -> str:
    """The résumé text. ``bullets`` holds the checked lines of each position, in order; the rest is the profile."""
    lines = []
    if contact := evidence.contact:
        parts = (contact.place, contact.phone, contact.email, *contact.links)
        lines += [f"# {plain(contact.name)}", " | ".join(p for p in parts if p)]
    work: list[str] = []
    for position, own in zip(evidence.positions, bullets, strict=True):
        where = f", {position.location}" if position.location else ""
        work.append(f"**{plain(position.title)}**, {plain(position.company)}{plain(where)} ({position.dates})")
        work += [f"- {line}" for line in own]
    lines += _section("Summary", [summary] if summary else [])
    lines += _section("Skills", [plain(line) for line in evidence.skill_lines])
    lines += _section("Experience", work)
    lines += _section("Projects", [line for p in evidence.projects for line in _project_lines(p)])
    lines += _section("Certifications", [plain(line) for line in evidence.certifications])
    coursework = [f"Coursework: {', '.join(evidence.coursework)}"] if evidence.coursework else []
    lines += _section("Education", [plain(line) for line in (*evidence.education, *coursework)])
    lines += _section("Languages", [plain(" · ".join(evidence.spoken_languages))] if evidence.spoken_languages else [])
    return "\n".join(lines)


def without_contact_header(text: str) -> str:
    """A rendered résumé from its first section on: the name, contact and link header never reaches a model."""
    if not text.startswith("# "):
        return text
    start = text.find("\n## ")
    return text[start + 1 :] if start >= 0 else ""


_RULE = re.compile(r"\s*(?:[*_-]\s*){3,}")
_LINE_MARK = re.compile(r"\s*(#{1,6}|[-*+•])\s+")


def preview_lines(text: str) -> list[tuple[LineKind, str]]:
    """The document as a person reads it: what each line is, and its words without any markup."""
    out: list[tuple[LineKind, str]] = []
    for line in text.splitlines():
        mark = _LINE_MARK.match(line)
        words = re.sub(r"[*`]+", "", line[mark.end():] if mark else line).strip()
        if not words or _RULE.fullmatch(line):
            continue
        if mark:
            out.append(("heading" if mark[1].startswith("#") else "item", words))
        else:
            out.append(("strong" if line.lstrip().startswith("**") else "text", words))
    return out
