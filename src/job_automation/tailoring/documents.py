"""Pure tailoring rules: evidence selection, résumé rendering and deterministic factuality and length flags.

Python renders employers, titles, dates, education and contact lines from confirmed facts; the model only
writes the summary, per-position bullets and the letter, so those text parts are all that can carry invention.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable

from job_automation.candidate.models import Candidate, plausible_person_name
from job_automation.jobs.models import DomainModel, JobRequirements
from job_automation.jobs.policies import normalize_label
from job_automation.shared.errors import DomainError

MAX_POSITIONS = 4
MAX_HIGHLIGHTS = 4
MAX_FACT_HIGHLIGHTS = 8
MAX_PROJECTS = 2
MAX_SKILLS = 24
MAX_RESUME_LINES = 60
LETTER_WORDS = (230, 320)
_CLICHES = (
    "passionate", "leverage", "synergy", "i am confident that", "grounded in", "drive impact",
    "cutting-edge", "fast-paced environment", "i am writing to apply",
    "although i have not", "although i haven't", "i do not have experience", "i don't have experience",
)  # fmt: skip
_NUMBER = re.compile(r"\d[\d,.]*%?")
_WORD = re.compile(r"[a-z0-9+#.]{3,}")
_ORG = re.compile(r"\b(?:[Aa]t|[Ff]or|[Ww]ith|[Ff]rom)\s+([A-Z][\w&.-]*(?:\s+[A-Z][\w&.-]*)*)")


class TailoringError(DomainError):
    """The candidate or posting cannot produce documents."""


class EvidencePosition(DomainModel):
    position_id: str
    company: str
    title: str
    dates: str
    highlights: tuple[str, ...]


class EvidenceProject(DomainModel):
    name: str
    highlights: tuple[str, ...]


class TailoringFacts(DomainModel):
    """Confirmed candidate facts selected for one posting. ``header``, education and the rendered sections
    other than the position bullets are never model input."""

    header: tuple[str, ...]
    education: tuple[str, ...]
    positions: tuple[EvidencePosition, ...]
    skills: tuple[str, ...]
    skill_lines: tuple[str, ...] = ()
    projects: tuple[EvidenceProject, ...] = ()
    certifications: tuple[str, ...] = ()
    summary: str = ""
    coursework: tuple[str, ...] = ()

    def model_text(self) -> str:
        """Everything the model may use: no contact, birth date or other personal fields."""
        rows = [
            f"[{p.position_id}] {p.title} at {p.company} ({p.dates})\n" + "\n".join(f"- {h}" for h in p.highlights)
            for p in self.positions
        ]
        projects = [f"Project {p.name}: " + " ".join(p.highlights) for p in self.projects]
        extra = []
        if self.summary:
            extra.append("Master summary: " + self.summary)
        if self.coursework:
            extra.append("Coursework: " + "; ".join(self.coursework))
        return "\n".join((*rows, *projects, "Skills: " + ", ".join(self.skills), *self.education, *extra))

    def full_text(self) -> str:
        return "\n".join((self.model_text(), *self.header, *self.certifications))


class PositionBullets(DomainModel):
    position_id: str
    bullets: tuple[str, ...]


class ResumeParts(DomainModel):
    summary: str
    positions: tuple[PositionBullets, ...]


class Draft(DomainModel):
    resume: ResumeParts
    letter: str


class Document(DomainModel):
    kind: str
    revision: int
    text: str
    flags: tuple[str, ...]

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()


class DocumentPair(DomainModel):
    job_id: str
    resume: Document
    letter: Document


def requirement_terms(reqs: JobRequirements) -> tuple[str, ...]:
    names = [t.name for g in reqs.professional for t in g.terms]
    names += [e.subject for e in reqs.experience if e.subject]
    names += [a.value for a in reqs.administrative]
    return tuple(dict.fromkeys(names))


def _words(text: str) -> set[str]:
    return set(_WORD.findall(text.casefold()))


def select_evidence(candidate: Candidate, terms: Iterable[str]) -> TailoringFacts:
    """Rank confirmed positions and skills by overlap with the posting's terms; deterministic, no model."""
    if candidate.intake_status != "ready":
        raise TailoringError("tailoring:candidate_not_ready")
    wanted = set().union(*(_words(t) for t in terms)) if terms else set()
    info = candidate.personal_info
    name = " ".join(p for p in (info.preferred_name or info.first_name, info.last_name) if p)
    if not name:
        raise TailoringError("tailoring:name_missing")
    if not all(plausible_person_name(p) for p in (info.preferred_name or info.first_name, info.last_name) if p):
        raise TailoringError("tailoring:name_invalid")
    skill_names = {s.name for s in candidate.skills if _words(s.name) & wanted or normalize_label(s.name) in wanted}
    ranked: list[tuple[int, int, EvidencePosition]] = []
    for employment in candidate.employment:
        for position in employment.positions:
            if not position.highlights:
                continue
            text = " ".join((position.title, *position.highlights))
            linked = {s.name for s in candidate.skills if position.position_id in s.position_ids}
            score = len(_words(text) & wanted) + len(linked & skill_names)
            dates = f"{position.start_date or ''} – {position.end_date or 'present'}".strip()
            by_fit = sorted(enumerate(position.highlights), key=lambda r: (-len(_words(r[1]) & wanted), r[0]))
            item = EvidencePosition(
                position_id=position.position_id, company=employment.company, title=position.title, dates=dates,
                highlights=tuple(h for _, h in by_fit[:MAX_FACT_HIGHLIGHTS]),
            )  # fmt: skip
            ranked.append((-score, len(ranked), item))
    chosen = tuple(item for _, _, item in sorted(ranked, key=lambda r: r[:2])[:MAX_POSITIONS])
    place = ", ".join(p for p in ((info.location.city, info.location.region) if info.location else ()) if p)
    education = tuple(
        ", ".join(p for p in (e.credential, e.program, e.institution, e.location) if p)
        + (f" ({'expected ' if e.end_date_status == 'expected' else ''}{e.end_date})" if e.end_date else "")
        for e in candidate.education
    )
    coursework = tuple(c for e in candidate.education for c in e.coursework[:6])
    header = tuple(p for p in (name, " | ".join(p for p in (info.email, info.phone_number, place) if p)) if p)
    grouped: dict[str, list[str]] = {}
    ordered = sorted(candidate.skills, key=lambda s: (s.name not in skill_names, s.name.casefold()))
    for skill in ordered[:MAX_SKILLS]:
        grouped.setdefault((skill.source_category or "").strip() or "Skills", []).append(skill.name)
    skill_lines = tuple(
        ", ".join(names) if label == "Skills" and len(grouped) == 1 else f"{label}: {', '.join(names)}"
        for label, names in grouped.items()
    )
    scored = sorted(
        (
            (-len(_words(" ".join((p.name, p.description or "", *p.highlights))) & wanted), i, p)
            for i, p in enumerate(candidate.projects)
            if p.highlights or p.description
        ),
        key=lambda r: r[:2],
    )
    projects = tuple(
        EvidenceProject(name=p.name, highlights=tuple(([p.description] if p.description else []) + p.highlights)[:3])
        for _, _, p in scored[:MAX_PROJECTS]
    )
    return TailoringFacts(
        header=header, education=education, positions=chosen, skills=tuple(s.name for s in ordered[:MAX_SKILLS]),
        skill_lines=skill_lines, projects=projects, certifications=tuple(c.name for c in candidate.credentials),
        summary=candidate.professional_summary or "", coursework=coursework,
    )  # fmt: skip


def render_resume(evidence: TailoringFacts, parts: ResumeParts) -> str:
    """Compose the résumé: model text only inside the summary and bullets of known positions."""
    bullets = {p.position_id: p.bullets for p in parts.positions}
    lines = [f"# {evidence.header[0]}"] if evidence.header else []
    lines += list(evidence.header[1:]) + ["", "## Summary", parts.summary.strip()]
    if evidence.skills:
        lines += ["", "## Skills", *(evidence.skill_lines or (", ".join(evidence.skills),))]
    lines += ["", "## Experience"]
    for position in evidence.positions:
        lines.append(f"**{position.title}**, {position.company} ({position.dates})")
        lines += [f"- {b.strip()}" for b in bullets.get(position.position_id, ())[:MAX_HIGHLIGHTS]]
    for heading, rows in (("Projects", evidence.projects), ("Certifications", evidence.certifications)):
        if rows:
            lines += ["", f"## {heading}"]
            for row in rows:
                if isinstance(row, EvidenceProject):
                    lines += [f"**{row.name}**", *(f"- {h}" for h in row.highlights)]
                else:
                    lines.append(row)
    if evidence.education:
        lines += ["", "## Education", *evidence.education]
    return "\n".join(lines)


def _known_org(captured: str, known: str) -> bool:
    """A capitalised run after at/for/with/from may trail into the next word ("Harbor Tools I"): accept any prefix."""
    words = captured.split()
    return any(" ".join(words[:n]).rstrip(".,-").casefold() in known for n in range(len(words), 0, -1))


def check(text: str, *, kind: str, allowed: str) -> tuple[str, ...]:
    """Deterministic flags only; a flag never triggers a call, repair, route change or upload block."""
    flags: list[str] = []
    seen = {n.rstrip(".,").replace(",", "") for n in _NUMBER.findall(allowed)}
    if any(n.rstrip(".,").replace(",", "") not in seen for n in _NUMBER.findall(text)):
        flags.append("unsupported_number")
    known = allowed.casefold()
    if any(not _known_org(org, known) for org in _ORG.findall(text)):
        flags.append("unsupported_employer")
    if kind == "resume" and len([line for line in text.splitlines() if line.strip()]) > MAX_RESUME_LINES:
        flags.append("resume_over_one_page")
    if kind == "letter":
        count = len(text.split())
        if not LETTER_WORDS[0] <= count <= LETTER_WORDS[1]:
            flags.append("letter_length")
    if any(phrase in text.casefold() for phrase in _CLICHES):
        flags.append("banned_phrase")
    return tuple(flags)
