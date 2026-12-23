"""The résumé and letter: their flags, what the writer returns, and the text a person reads."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict

from job_automation.jobs.domain.models import DomainModel
from job_automation.shared.errors import DomainError

# Under about 60 words, opening and closing included, a letter says nothing; above 400 nobody reads it.
LETTER_WORDS: Final = (60, 400)
SHORTEST_LETTER: Final = 45  # accepted from the rewrite: about 30 words are code's, the rest is a real sentence or two
MAX_BULLETS: Final = 4
RESUME_RENDERER_VERSION: Final[str] = "resume-render-v9"
TAILORING_VERSION: Final[str] = "tailoring-draft-v17"

GateOutcome = Literal["passed", "revised", "parked"]
# A document with one of these gets one rewrite; if it is still there, the job is skipped.
HARD_FLAGS: Final = frozenset({"unsupported_work", "letter_length"})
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
    return " ".join(re.sub(r"[*`]+", "", text).split())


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
        work.append(f"**{plain(position.title)}**, {plain(position.company)}{where} ({position.dates})")
        work += [f"- {line}" for line in own]
    lines += _section("Summary", [summary] if summary else [])
    lines += _section("Skills", evidence.skill_lines)
    lines += _section("Experience", work)
    lines += _section("Projects", [line for p in evidence.projects for line in _project_lines(p)])
    lines += _section("Certifications", evidence.certifications)
    coursework = [f"Coursework: {', '.join(evidence.coursework)}"] if evidence.coursework else []
    lines += _section("Education", [*evidence.education, *coursework])
    lines += _section("Languages", [" · ".join(evidence.spoken_languages)] if evidence.spoken_languages else [])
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
