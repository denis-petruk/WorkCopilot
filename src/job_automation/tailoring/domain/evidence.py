"""What the writer is told: the posting in short and the confirmed facts. The model picks among them."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Final

from job_automation.candidate.domain.models import (
    Candidate,
    Credential,
    Education,
    Employment,
    Position,
    Project,
    plausible_person_name,
)
from job_automation.jobs.domain.models import Job, JobModel
from job_automation.shared.egress import bare_link, one_per_account
from job_automation.tailoring.domain.documents import (
    EvidenceHeader,
    EvidencePosition,
    EvidenceProject,
    TailoringError,
    TailoringFacts,
    printed_lines,
)

_REPOSITORY: Final = re.compile(r"(?:github|gitlab)\.com/[^/]+/.", re.IGNORECASE)
_MAX_POSITIONS: Final = 4
_MAX_PROJECTS: Final = 2
_MAX_SKILLS, _SKILL_LINES = 30, 5
_POSTING_CAP: Final = 2_200
_MAX_LINES: Final = 12  # of one job
MONTHS: Final = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_NEGATED: Final = re.compile(r"\b(?:not|never|without|no)\b|n['’]t\b", re.IGNORECASE)
_SENTENCES: Final = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9])")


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


def requirement_terms(asks: JobModel) -> tuple[str, ...]:
    named = (*(skill.name for skill in asks.required_skills), *asks.preferred_skills)
    return tuple(dict.fromkeys(part.strip() for name in named for part in name.split(" or ") if part.strip()))


def posting_text(job: Job) -> str:
    """The posting for the writer, from extracted fields only."""
    asks, lines = job.asks, [f"{job.posting.title} - {job.posting.company}"]
    if asks.min_years:
        lines.append(f"{asks.min_years:g}+ years of experience")
    if asks.required_skills:
        lines.append(f"Must have: {', '.join(skill.name for skill in asks.required_skills)}")
    if asks.preferred_skills:
        lines.append(f"Nice to have: {', '.join(asks.preferred_skills)}")
    lines += [f"- {line}" for line in (*asks.requirements, *asks.duties)]
    return "\n".join(dict.fromkeys(" ".join(line.split()) for line in lines))[:_POSTING_CAP]


def writer_facts(evidence: TailoringFacts) -> tuple[str, tuple[Fact, ...]]:
    """The numbered facts as the writer reads them."""
    rows = [(i, h) for i, p in enumerate(evidence.positions) for h in p.highlights[:_MAX_LINES] if not negated(h)]
    others = [f"Project {p.name}: {line}" for p in evidence.projects for line in p.highlights]
    others += [f"Certificate: {c}" for c in evidence.certifications]
    others += [f"Coursework: {c}" for c in evidence.coursework]
    others += [f"Summary: {evidence.summary}"] if evidence.summary else []
    others = [line for line in others if not negated(line)]
    skills = f"Skills: {', '.join(line.partition(': ')[2] for line in evidence.skill_lines)}"
    facts = [Fact(f"F{n}", text, i) for n, (i, text) in enumerate(rows, 1)]
    facts += [Fact(f"F{n}", text, None) for n, text in enumerate(others, len(rows) + 1)]
    out: list[str] = []
    for i, p in enumerate(evidence.positions):
        out.append(f"[P{i + 1}] {p.title} at {p.company} ({p.dates})")
        out += [f"{f.fact_id}: {f.text}" for f in facts if f.position == i]
    if evidence.skill_lines:
        out.append(skills)
    out += [f"{f.fact_id}: {f.text}" for f in facts if f.position is None]
    return "\n".join(out), tuple(facts)


def date_label(raw: str | None) -> str:
    """A stored date as a résumé prints it: "Mar 2025", or the bare year when that is all the profile has."""
    if not raw:
        return ""
    year, *rest = raw.split("-")
    return f"{MONTHS[int(rest[0]) - 1]} {year}" if rest else year


def _place(city: str | None, region: str | None, country: str | None) -> str:
    return ", ".join(p for p in (city, region or country) if p) if city else ""


def _is_current(position: Position) -> bool:
    return not position.end_date and position.is_current is not False


def _position(employer: Employment, position: Position) -> EvidencePosition:
    end = "Present" if _is_current(position) else date_label(position.end_date)
    where = position.location
    kind = (position.employment_type or "").casefold()
    tag = next((t for t in ("Co-op", "Internship") if t[:5].casefold() in kind), "")
    add = tag and tag[:5].casefold() not in position.title.casefold()  # unless the title already says it
    return EvidencePosition(
        company=employer.company, title=f"{position.title} ({tag})" if add else position.title,
        dates=" – ".join(p for p in (date_label(position.start_date), end) if p),
        highlights=tuple(position.highlights),
        location="Remote" if where == "remote" else _place(where.city, where.region, where.country) if where else None,
    )  # fmt: skip


def _contact(candidate: Candidate) -> EvidenceHeader:
    info = candidate.personal_info
    names = [p for p in (info.first_name, info.last_name) if p]
    if not names:
        raise TailoringError("tailoring:name_missing")
    if not all(plausible_person_name(p) for p in names):
        raise TailoringError("tailoring:name_invalid")
    where = info.location
    beside = {link.url for project in candidate.projects for link in project.links}  # each is printed at its project
    listed = (link.url for link in candidate.links if link.url not in beside)
    own = [url for url in listed if not _REPOSITORY.match(bare_link(url))]
    return EvidenceHeader(
        name=" ".join(names), place=_place(where.city, where.region, where.country) if where else "",
        phone=info.phone_number, email=info.email,
        links=one_per_account(url.rstrip("/") for url in own),
    )  # fmt: skip


def _skill_lines(candidate: Candidate, wanted: frozenset[str], shown: str) -> tuple[str, ...]:
    """The skill the printed work names most, then the asked ones, then the others the work names, under the profile's
    own categories, while there is room. A category once begun takes every skill the work names."""
    held = {s.name.casefold(): s for s in candidate.skills if len(s.name.split()) <= 4}
    named = {name for name in held if name in shown.casefold()}

    def times(name: str) -> int:
        return len(re.findall(rf"(?<!\w){re.escape(name)}(?!\w)", shown, re.IGNORECASE))

    most = max(sorted(named), key=times, default="")
    ranked = sorted(
        held.items(), key=lambda s: (s[0] != most, not content_words([s[1].name]) <= wanted, s[0] not in named)
    )
    lines: dict[str, str] = {}
    for n, (name, skill) in enumerate(ranked):
        group = skill.source_category or "Other"
        if n >= _MAX_SKILLS and not (group in lines and name in named):
            continue
        longer = {**lines, group: f"{lines[group]}, {skill.name}" if group in lines else f"{group}: {skill.name}"}
        if sum(map(printed_lines, longer.values())) <= _SKILL_LINES:
            lines = longer
    return tuple(lines.values())


def _credential_line(credential: Credential) -> str:
    issued = ", ".join(p for p in (credential.issuer, date_label(credential.date)) if p)
    line = f"{credential.name} — {issued}" if issued else credential.name
    return " ".join((f"{line}: {credential.description}" if credential.description else line).split())


def _is_expected(education: Education, today: date) -> bool:
    end = education.end_date
    return education.end_date_status == "expected" or bool(end and end > today.isoformat()[: len(end)])


def _education_line(education: Education, today: date) -> str:
    when = ("expected" if _is_expected(education, today) else "", date_label(education.end_date))
    degree = "" if (education.program or "").startswith(education.credential or "") else education.credential
    parts = (degree, education.program, education.institution, education.location)
    line = ", ".join(p for p in parts if p)
    return f"{line} ({' '.join(w for w in when if w)})" if any(when) else line


def _project(project: Project) -> EvidenceProject:
    lines = project.highlights or sentences(project.description or "")
    return EvidenceProject(
        name=project.name, tech_stack=project.tech_stack or "", highlights=tuple(lines[:3]),
        link=next((link.url.rstrip("/") for link in project.links if "/" in bare_link(link.url).rstrip("/")), ""),
    )  # fmt: skip


def select_evidence(candidate: Candidate, wanted: frozenset[str], today: date) -> TailoringFacts:
    """The confirmed facts for one posting: current jobs, then the newest, and the projects that fit ``wanted``."""
    if candidate.intake_status != "ready":
        raise TailoringError("tailoring:candidate_not_ready")
    jobs = [(e, p) for e in candidate.employment for p in e.positions if p.highlights]
    jobs.sort(key=lambda job: (_is_current(job[1]), job[1].start_date or ""), reverse=True)
    described = sorted(
        (p for p in candidate.projects if p.highlights or p.description),
        key=lambda p: -len(content_words((p.name, p.description or "", *p.highlights)) & wanted),
    )
    positions = [_position(e, p) for e, p in jobs[:_MAX_POSITIONS]]
    projects = [_project(p) for p in described[:_MAX_PROJECTS]]
    shown = [line for p in positions for line in p.highlights]
    shown += [line for p in projects for line in (*p.highlights, p.tech_stack)]
    return TailoringFacts(
        contact=_contact(candidate), positions=tuple(positions), projects=tuple(projects),
        skill_lines=_skill_lines(candidate, wanted, "\n".join(shown)),
        skills=tuple({skill.name.casefold(): skill.name for skill in candidate.skills}.values()),
        certifications=tuple(map(_credential_line, candidate.credentials[:3])),
        education=tuple(_education_line(e, today) for e in candidate.education),
        coursework=tuple(course for e in candidate.education for course in e.coursework)[:6],
        summary=candidate.professional_summary or "",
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
