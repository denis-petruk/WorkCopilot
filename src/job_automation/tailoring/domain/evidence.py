"""What the writer is told: the posting in short, and the confirmed facts that fit it best."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Final, TypeVar

from job_automation.candidate.domain.dates import parse_iso_partial_date
from job_automation.candidate.domain.models import (
    Candidate,
    Credential,
    Education,
    Employment,
    Position,
    Project,
    plausible_person_name,
)
from job_automation.jobs.domain.models import Job, JobRequirements
from job_automation.skills.domain.models import CandidateSkill
from job_automation.tailoring.domain.documents import (
    EvidenceHeader,
    EvidencePosition,
    EvidenceProject,
    TailoringError,
    TailoringFacts,
)

_T = TypeVar("_T")
_MAX_POSITIONS: Final = 4
_MAX_HIGHLIGHTS: Final = 8  # facts offered per position; the résumé prints at most four
_MAX_PROJECTS: Final = 2
_MAX_COURSEWORK: Final = 6
_POSTING_CAP: Final = 2_200
_FACTS_CAP: Final = 9_000
MONTHS: Final = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
# Group -> (words that mark a profile's own category as this group, skills that belong to it); printed in this order.
_SKILL_GROUPS: Final[Mapping[str, tuple[str, str]]] = {
    "Languages": ("language programming", "python java kotlin go c# typescript javascript ruby rust scala"),
    "Backend & APIs": (
        "backend back-end api server", "rest graphql fastapi django spring flask .net asp.net entity_framework"
    ),
    "Frontend": ("frontend front-end ui web", "react vue vue.js angular html html5 css css3"),
    "Cloud & DevOps": (
        "cloud devops infra ci/cd platform", "aws azure gcp docker kubernetes terraform github github_actions ci/cd git"
    ),
    "Testing": ("test qa quality", "pytest junit xunit nunit mstest tdd"),
    "Databases": (
        "database data storage warehouse sql", "sql postgresql mysql redis mongodb sqlite t-sql sql_server"
    ),
    "Data & BI": ("analytics", "power_bi tableau excel"),
    "Other": ("", ""),
}  # fmt: skip
_NEGATED: Final = re.compile(r"\b(?:not|never|without|no)\b|n['’]t\b", re.IGNORECASE)
_SENTENCES: Final = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9])")
_OFFER: Final = re.compile(
    r"\b(?:benefits?|salary|salaries|pay|per hour|pension|dental|vacation|equal opportunity|eeo|"
    r"accommodations?|diversity)\b|\$",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class Fact:
    """One numbered line for the writer; ``position`` is the index of the job it belongs to."""

    fact_id: str
    text: str
    position: int | None


@dataclass(frozen=True, slots=True)
class CredentialStatus:
    parts: tuple[str, ...]
    """Credential, programme and school. Never where the school is."""
    end: str | None
    expected: bool


def negated(text: str) -> bool:
    """Says what was not the case. A model drops the "not" too easily, so it never gets such a fact."""
    return _NEGATED.search(text) is not None


def sentences(text: str) -> list[str]:
    return [s for s in _SENTENCES.split(" ".join(text.split())) if s]


def content_words(lines: Iterable[str]) -> frozenset[str]:
    words = {w for line in lines for w in re.findall(r"[a-z0-9+#.]{2,}", line.casefold())}
    return frozenset(w.rstrip(".") for w in words if len(w) > 2 or w in {"go", "c#", "ml", "ai"})


def requirement_terms(reqs: JobRequirements) -> tuple[str, ...]:
    names = [t.name for g in reqs.professional for t in g.terms]
    return tuple(dict.fromkeys((*names, *(e.subject for e in reqs.experience if e.subject))))


def posting_text(job: Job, reqs: JobRequirements) -> str:
    """The posting for the writer, from extracted fields only: no pay, benefits or equal-opportunity text."""
    where, asks = job.posting.location, job.asks
    place = [where.city, where.region] if where else []
    lines = [f"{job.posting.title} - {', '.join(p for p in (job.posting.company, *place) if p)}"]
    if asks.min_years:
        lines.append(f"{asks.min_years:g}+ years of experience")
    for importance, label in (("required", "Must have"), ("preferred", "Nice to have")):
        names = dict.fromkeys(t.name for g in reqs.professional if g.importance == importance for t in g.terms)
        if names:
            lines.append(f"{label}: {', '.join(names)}")
    lines += [f"- {line}" for line in (*asks.requirement_lines, *asks.duties, *(n.line for n in asks.non_skill))]
    kept: list[str] = []
    for line in dict.fromkeys(" ".join(line.split()) for line in lines):
        if not _OFFER.search(line) and len("\n".join((*kept, line))) <= _POSTING_CAP:
            kept.append(line)
    return "\n".join(kept)


def writer_facts(evidence: TailoringFacts, wanted: frozenset[str]) -> tuple[str, tuple[Fact, ...]]:
    """The numbered facts as the writer reads them. When they are too long the least fitting go, whole."""
    rows = [(i, h) for i, p in enumerate(evidence.positions) for h in p.highlights if not negated(h)]
    others = [f"Project {p.name}: {line}" for p in evidence.projects for line in p.highlights or (p.tagline,)]
    others += [f"Certificate: {c}" for c in evidence.certifications]
    others += [f"Coursework: {c}" for c in evidence.coursework]
    others += [f"Summary: {evidence.summary}"] if evidence.summary else []
    others = [line for line in others if not negated(line) and not line.endswith(": ")]
    rest = f"Skills: {', '.join(evidence.skills)}\n" + "\n".join(others)
    while len(rest) + sum(len(text) for _, text in rows) > _FACTS_CAP:
        owners = [i for i, _ in rows]
        spare = [row for row in rows if owners.count(row[0]) > 1]
        if not spare:
            break
        rows.remove(min(reversed(spare), key=lambda row: len(content_words([row[1]]) & wanted)))
    facts = [Fact(f"F{n}", text, i) for n, (i, text) in enumerate(rows, 1)]
    facts += [Fact(f"F{n}", text, None) for n, text in enumerate(others, len(rows) + 1)]
    out: list[str] = []
    for i, p in enumerate(evidence.positions):
        out.append(f"[P{i + 1}] {p.title} at {p.company} ({p.dates})")
        out += [f"{f.fact_id}: {f.text}" for f in facts if f.position == i]
    if evidence.skills:
        out.append(f"Skills: {', '.join(evidence.skills)}")
    out += [f"{f.fact_id}: {f.text}" for f in facts if f.position is None]
    return "\n".join(out), tuple(facts)


def date_label(raw: str | None) -> str:
    """A stored date as a résumé prints it: "Mar 2025", or the bare year when that is all the profile has."""
    parsed = parse_iso_partial_date(raw)
    if not parsed.year:
        return ""
    return f"{MONTHS[parsed.month - 1]} {parsed.year}" if parsed.month else str(parsed.year)


def _place(city: str | None, region: str | None, country: str | None) -> str:
    return ", ".join(p for p in (city, region or country) if p) if city else ""


def _is_current(position: Position) -> bool:
    return not position.end_date and position.is_current is not False


def _position(employer: Employment, position: Position, wanted: frozenset[str]) -> EvidencePosition:
    """One job, its facts ordered by fit with the posting."""
    end = "Present" if _is_current(position) else date_label(position.end_date)
    where = position.location
    kind = (position.employment_type or "").casefold()
    tag = "Co-op" if "co-op" in kind or "coop" in kind else "Internship" if "intern" in kind else ""
    shown = tag and tag[:6].casefold() in position.title.casefold()  # the title already says it
    return EvidencePosition(
        company=employer.company, title=f"{position.title} ({tag})" if tag and not shown else position.title,
        dates=" – ".join(p for p in (date_label(position.start_date), end) if p),
        highlights=tuple(_by_fit(position.highlights, wanted, str)[:_MAX_HIGHLIGHTS]),
        location="Remote" if where == "remote" else _place(where.city, where.region, where.country) if where else None,
    )  # fmt: skip


def _by_fit(items: Iterable[_T], wanted: frozenset[str], text: Callable[[_T], str]) -> list[_T]:
    return sorted(items, key=lambda item: -len(content_words([text(item)]) & wanted))


def _contact(candidate: Candidate) -> EvidenceHeader:
    info = candidate.personal_info
    names = [p for p in (info.preferred_name or info.first_name, info.last_name) if p]
    if not names:
        raise TailoringError("tailoring:name_missing")
    if not all(plausible_person_name(p) for p in names):
        raise TailoringError("tailoring:name_invalid")
    where = info.location
    return EvidenceHeader(
        name=" ".join(names), place=_place(where.city, where.region, where.country) if where else "",
        phone=info.phone_number, email=info.email, links=tuple(link.url for link in candidate.links),
    )  # fmt: skip


def _skill_group(skill: CandidateSkill) -> str:
    """The group the profile's own category names, else the one that lists the skill."""
    own = (skill.source_category or "").casefold()
    for group, (hints, _) in _SKILL_GROUPS.items():
        if own == group.casefold() or any(hint in own for hint in hints.split()):
            return group
    name = "_".join(skill.name.casefold().split(" (")[0].split())
    return next((group for group, (_, names) in _SKILL_GROUPS.items() if name in names.split()), "Other")


def _skills(candidate: Candidate, wanted: frozenset[str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Every confirmed skill, the asked ones first: a reader notices a missing one, not a longer line."""
    chosen = {skill.name.casefold(): skill for skill in candidate.skills}
    ranked = _by_fit(chosen.values(), wanted, lambda skill: skill.name)
    lines = []
    for group in _SKILL_GROUPS:
        if names := [s.name for s in ranked if _skill_group(s) == group]:
            lines.append(f"{group}: {', '.join(names)}")
    return tuple(s.name for s in ranked), tuple(lines)


def _credential_line(credential: Credential) -> str:
    issued = ", ".join(p for p in (credential.issuer, date_label(credential.date)) if p)
    line = f"{credential.name} — {issued}" if issued else credential.name
    return " ".join((f"{line}: {credential.description}" if credential.description else line).split())


def _is_expected(education: Education, today: date) -> bool:
    end = education.end_date
    return education.end_date_status == "expected" or bool(end and end > today.isoformat()[: len(end)])


def _education_line(education: Education, today: date) -> str:
    when = ("expected" if _is_expected(education, today) else "", date_label(education.end_date))
    parts = (education.credential, education.program, education.institution, education.location)
    line = ", ".join(p for p in parts if p)
    return f"{line} ({' '.join(w for w in when if w)})" if any(when) else line


def _project(project: Project) -> EvidenceProject:
    return EvidenceProject(
        name=project.name, highlights=tuple(project.highlights[:3]), tagline=project.description or "",
        tech_stack=project.tech_stack or "",
    )  # fmt: skip


def select_evidence(candidate: Candidate, wanted: frozenset[str], today: date) -> TailoringFacts:
    """The confirmed facts for one posting, best fit first; no model is involved."""
    if candidate.intake_status != "ready":
        raise TailoringError("tailoring:candidate_not_ready")
    jobs = [(e, p) for e in candidate.employment for p in e.positions if p.highlights]
    jobs.sort(key=lambda job: (_is_current(job[1]), job[1].start_date or ""), reverse=True)  # current, then newest
    skills, skill_lines = _skills(candidate, wanted)
    described = [p for p in candidate.projects if p.highlights or p.description]
    projects = _by_fit(described, wanted, lambda p: " ".join((p.name, p.description or "", *p.highlights)))
    courses = [course for education in candidate.education for course in education.coursework]
    return TailoringFacts(
        contact=_contact(candidate), positions=tuple(_position(e, p, wanted) for e, p in jobs[:_MAX_POSITIONS]),
        skills=skills, skill_lines=skill_lines,
        projects=tuple(_project(p) for p in projects[:_MAX_PROJECTS]),
        certifications=tuple(_by_fit(map(_credential_line, candidate.credentials), wanted, str)[:3]),
        education=tuple(_education_line(e, today) for e in candidate.education),
        coursework=tuple(_by_fit(courses, wanted, str)[:_MAX_COURSEWORK]), summary=candidate.professional_summary or "",
        spoken_languages=tuple(f"{x.name} ({x.proficiency})" if x.proficiency else x.name for x in candidate.languages),
    )  # fmt: skip


def credential_status(candidate: Candidate, today: date) -> tuple[CredentialStatus, ...]:
    """Education known to have ended, or expected: the profile says so or it ends after ``today``."""
    return tuple(
        CredentialStatus(
            parts=tuple(p for p in (e.credential, e.program, e.institution) if p), end=e.end_date,
            expected=_is_expected(e, today),
        )
        for e in candidate.education if e.end_date or _is_expected(e, today)
    )  # fmt: skip


def context_block(today: date, credentials: Sequence[CredentialStatus]) -> str:
    """The date and what is finished. Nothing about where the candidate lives."""
    rows = [
        f"- {', '.join(c.parts)}: {'expected' if c.expected else 'completed'}" + (f", ends {c.end}" if c.end else "")
        for c in credentials
    ]
    return "\n".join((f"Date: {today.isoformat()}", *rows[:4]))
