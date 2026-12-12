"""Pure tailoring rules: evidence selection, résumé rendering and deterministic factuality and length flags.

Python renders employers, titles, dates, education and contact lines from confirmed facts; the model only
writes the summary, per-position bullets and the letter, so those text parts are all that can carry invention.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from datetime import date

from job_automation.candidate.dates import parse_iso_partial_date
from job_automation.candidate.models import Candidate, plausible_person_name
from job_automation.jobs.models import DomainModel, Job, JobRequirements
from job_automation.jobs.policies import normalize_label
from job_automation.shared.errors import DomainError

MAX_POSITIONS = 4
MAX_HIGHLIGHTS = 4
MAX_FACT_HIGHLIGHTS = 8
MAX_PROJECTS = 2
MAX_SKILLS = 24
_SKILL_FLOOR = 6
MAX_CERTS = 3
MAX_COURSEWORK = 6
MAX_RESUME_LINES = 60
LETTER_WORDS = (230, 320)
_POSTING_CAP = 1800
_FACTS_CAP = 2700
_CLICHES = (
    "passionate", "leverage", "synergy", "i am confident that", "grounded in", "drive impact",
    "cutting-edge", "fast-paced environment", "i am writing to apply",
    "although i have not", "although i haven't", "i do not have experience", "i don't have experience",
)  # fmt: skip
_NUMBER = re.compile(r"\d[\d,.]*%?")
_WORD = re.compile(r"[a-z0-9+#.]{2,}")
_SHORT_SKILLS = frozenset({"go", "c#", "ml", "ai"})
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_GROUPS = ("Languages", "Backend & APIs", "Frontend", "Cloud & DevOps", "Testing", "Databases", "Other")
_SKILL_GROUPS: dict[str, str] = {
    **dict.fromkeys(("python", "java", "kotlin", "go", "c#", "typescript", "javascript"), "Languages"),
    **dict.fromkeys(("rest", "graphql", "fastapi", "django", "spring", "flask"), "Backend & APIs"),
    **dict.fromkeys(("react", "vue", "angular"), "Frontend"),
    **dict.fromkeys(("aws", "azure", "gcp", "docker", "kubernetes", "terraform"), "Cloud & DevOps"),
    **dict.fromkeys(("pytest", "junit"), "Testing"),
    **dict.fromkeys(("db", "sql", "postgresql", "mysql", "redis", "mongodb"), "Databases"),
}  # fmt: skip
_ORG = re.compile(r"\b(?:[Aa]t|[Ff]or|[Ww]ith|[Ff]rom)\s+([A-Z][\w&.-]*(?:\s+[A-Z][\w&.-]*)*)")


class TailoringError(DomainError):
    """The candidate or posting cannot produce documents."""


class EvidencePosition(DomainModel):
    position_id: str
    company: str
    title: str
    dates: str
    highlights: tuple[str, ...]
    location: str | None = None


class EvidenceProject(DomainModel):
    name: str
    highlights: tuple[str, ...]
    tagline: str | None = None


class EvidenceHeader(DomainModel):
    name: str
    city: str | None = None
    phone: str | None = None
    email: str | None = None
    links: tuple[str, ...] = ()


class EvidenceCredential(DomainModel):
    name: str
    issuer: str | None = None
    date: str = ""
    description: str | None = None


class PostingBrief(DomainModel):
    title: str
    company_line: str
    must_haves: tuple[str, ...] = ()
    nice_to_haves: tuple[str, ...] = ()
    duties: tuple[str, ...] = ()


class ModelBrief(DomainModel):
    posting: str
    facts: str
    fact_ids: tuple[str, ...]
    dropped: int
    skills_zero_fill: int = 0


def _fit(head: list[str], items: list[str], cap: int) -> tuple[str, int]:
    """Join ``head`` and ``items``; drop whole trailing items until within ``cap``."""
    kept = list(items)
    while kept and len("\n".join([*head, *kept])) > cap:
        kept.pop()
    return "\n".join([*head, *kept]), len(items) - len(kept)


def posting_brief(job: Job, reqs: JobRequirements) -> PostingBrief:
    """Model-facing posting summary from extracted fields only (no benefits, EEO or pay text)."""
    where = job.posting.location
    place = ", ".join(p for p in (where.city, where.region) if p) if where else ""

    def names(imp: str) -> tuple[str, ...]:
        return tuple(dict.fromkeys(t.name for g in reqs.professional if g.importance == imp for t in g.terms))

    duties = tuple(dict.fromkeys(g.evidence.quote for g in reqs.professional if g.importance == "required"))
    return PostingBrief(
        title=job.posting.title,
        company_line=", ".join(p for p in (job.posting.company, place) if p),
        must_haves=names("required"),
        nice_to_haves=names("preferred"),
        duties=duties,
    )


class TailoringFacts(DomainModel):
    """Confirmed candidate facts selected for one posting. ``header``, education and the rendered sections
    other than the position bullets are never model input."""

    header: tuple[str, ...]
    education: tuple[str, ...]
    positions: tuple[EvidencePosition, ...]
    skills: tuple[str, ...]
    skill_lines: tuple[str, ...] = ()
    projects: tuple[EvidenceProject, ...] = ()
    certifications: tuple[EvidenceCredential, ...] = ()
    summary: str = ""
    coursework: tuple[str, ...] = ()
    contact: EvidenceHeader | None = None
    skill_groups: tuple[tuple[str, tuple[str, ...]], ...] = ()
    spoken_languages: tuple[str, ...] = ()
    skills_zero_fill: int = 0

    def model_text(self) -> str:
        """Everything the model may use: no contact, birth date or other personal fields."""
        rows = [
            f"[{p.position_id}] {p.title} at {p.company} ({p.dates})\n" + "\n".join(f"- {h}" for h in p.highlights)
            for p in self.positions
        ]
        projects = [
            f"Project {p.name}: " + " ".join(([p.tagline] if p.tagline else []) + list(p.highlights))
            for p in self.projects
        ]
        extra = []
        if self.summary:
            extra.append("Master summary: " + self.summary)
        if self.coursework:
            extra.append("Coursework: " + "; ".join(self.coursework))
        return "\n".join((*rows, *projects, "Skills: " + ", ".join(self.skills), *self.education, *extra))

    def model_brief(self, posting: PostingBrief) -> ModelBrief:
        """Capped posting and ranked ``F1..Fn`` fact blocks; whole lowest-ranked items are dropped, never cut."""
        items: list[tuple[str, str]] = [  # (header, text); header "" = none
            (f"[{p.position_id}] {p.title} at {p.company} ({p.dates})", h) for p in self.positions for h in p.highlights
        ]
        skills = [f"Skills: {', '.join(self.skills)}"] if self.skills else []
        n_pos = len(items)
        items += [("", f"Project {p.name}: {h}") for p in self.projects for h in p.highlights]
        items += [
            ("", f"Cert {c.name}: {', '.join(x for x in (c.issuer, c.date) if x) or (c.description or '')}")
            for c in self.certifications
        ]
        items += [("", t) for t in (*self.coursework, *([self.summary] if self.summary else []))]

        def render(n: int) -> str:
            out: list[str] = []
            last = ""
            for i, (hdr, text) in enumerate(items[:n], 1):
                if hdr and hdr != last:
                    out.append(hdr)
                last = hdr
                if i == n_pos + 1:
                    out.extend(skills)
                out.append(f"F{i}: {text}")
            if n <= n_pos:
                out.extend(skills)
            return "\n".join(out)

        kept = len(items)
        while kept and len(render(kept)) > _FACTS_CAP:
            kept -= 1
        facts, dropped = render(kept), len(items) - kept
        must, nice = list(posting.must_haves), list(posting.nice_to_haves)

        def head_of() -> list[str]:
            out = [f"{posting.title} - {posting.company_line}"[:_POSTING_CAP]]
            out += ["Must have: " + ", ".join(must)] if must else []
            return out + (["Nice to have: " + ", ".join(nice)] if nice else [])

        while nice and len("\n".join(head_of())) > _POSTING_CAP:
            nice.pop()
            dropped += 1
        while must and len("\n".join(head_of())) > _POSTING_CAP:
            must.pop()
            dropped += 1
        text, cut = _fit(head_of(), [f"- {d}" for d in posting.duties], _POSTING_CAP)
        return ModelBrief(
            posting=text, facts=facts, fact_ids=tuple(f"F{i}" for i in range(1, kept + 1)), dropped=dropped + cut,
            skills_zero_fill=self.skills_zero_fill,
        )

    def full_text(self) -> str:
        certs = (" ".join(p for p in (c.name, c.issuer, c.date, c.description) if p) for c in self.certifications)
        return "\n".join((self.model_text(), *self.header, *certs))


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


def relevance_words(reqs: JobRequirements) -> frozenset[str]:
    quotes = [a.evidence.quote for a in reqs.administrative] + [e.evidence.quote for e in reqs.experience]
    for group in reqs.professional:
        quotes += [group.evidence.quote, *(t.evidence.quote for t in group.terms)]
    return frozenset(set().union(*(_words(t) for t in (*requirement_terms(reqs), *quotes))))


def month_label(d: date | None, current: bool) -> str:
    if current:
        return "Present"
    if d is None:
        return ""
    return f"{_MONTHS[d.month - 1]} {d.year}"


def skill_group(name: str, source_category: str | None) -> str:
    key = name.split(" (", 1)[0].strip().casefold()
    if key in _SKILL_GROUPS:
        return _SKILL_GROUPS[key]
    return source_category if source_category in _GROUPS else "Other"


def _month(value: str | None) -> date | None:
    parsed = parse_iso_partial_date(value)
    return date(parsed.year, parsed.month or 1, 1) if parsed.year else None


def _score(text: str, words: set[str]) -> int:
    return len(_words(text) & words)


def _words(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.casefold()) if len(w) >= 3 or w in _SHORT_SKILLS}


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
    ranked: list[tuple[bool, str, EvidencePosition]] = []
    for employment in candidate.employment:
        for position in employment.positions:
            if not position.highlights:
                continue
            current = not position.end_date and position.is_current is not False
            span = " – ".join(
                p
                for p in (
                    month_label(_month(position.start_date), False),
                    month_label(_month(position.end_date), current),
                )
                if p
            )
            where = position.location
            place_name = (
                "Remote"
                if where == "remote"
                else ", ".join(p for p in (where.city, where.region) if p)
                if where
                else ""
            )
            by_fit = sorted(enumerate(position.highlights), key=lambda r: (-_score(r[1], wanted), r[0]))
            item = EvidencePosition(
                position_id=position.position_id, company=employment.company, title=position.title, dates=span,
                highlights=tuple(h for _, h in by_fit[:MAX_FACT_HIGHLIGHTS]), location=place_name or None,
            )  # fmt: skip
            ranked.append((current, position.start_date or "", item))
    ranked.sort(key=lambda r: r[1], reverse=True)
    ranked.sort(key=lambda r: not r[0])
    chosen = tuple(item for *_, item in ranked[:MAX_POSITIONS])
    place = ", ".join(p for p in ((info.location.city, info.location.region) if info.location else ()) if p)
    education = tuple(
        ", ".join(p for p in (e.credential, e.program, e.institution, e.location) if p)
        + (f" ({'expected ' if e.end_date_status == 'expected' else ''}{e.end_date})" if e.end_date else "")
        for e in candidate.education
    )
    links = tuple(link.url for link in candidate.links)
    contact = EvidenceHeader(
        name=name,
        city=info.location.city if info.location else None,
        phone=info.phone_number,
        email=info.email,
        links=links,
    )
    header = tuple(p for p in (name, " | ".join(p for p in (info.email, info.phone_number, place) if p)) if p)
    scored = [
        (_score(sk.name, wanted) + (normalize_label(sk.name) in wanted), i, sk) for i, sk in enumerate(candidate.skills)
    ]
    hits = sorted((r for r in scored if r[0]), key=lambda r: (-r[0], r[1]))[:MAX_SKILLS]
    fill = [r for r in scored if not r[0]][: max(0, _SKILL_FLOOR - len(hits))]
    ordered = [sk for _, _, sk in (*hits, *fill)]
    buckets: dict[str, list[str]] = {g: [] for g in _GROUPS}
    for sk in ordered:
        buckets[skill_group(sk.name, sk.source_category)].append(sk.name)
    skill_groups = tuple((g, tuple(n)) for g, n in buckets.items() if n)
    skill_lines = tuple(f"{g}: {', '.join(n)}" for g, n in skill_groups)
    certs = sorted(
        (
            (_score(" ".join(p for p in (c.name, c.issuer, c.description) if p), wanted), i, c)
            for i, c in enumerate(candidate.credentials)
        ),
        key=lambda r: (-r[0], r[1]),
    )
    credentials = tuple(
        EvidenceCredential(
            name=c.name, issuer=c.issuer, date=month_label(_month(c.date), False), description=c.description
        )
        for n, _, c in certs[:MAX_CERTS]
        if n
    )
    course = sorted(
        enumerate(c for e in candidate.education for c in e.coursework), key=lambda r: (-_score(r[1], wanted), r[0])
    )
    coursework = tuple(c for _, c in course[:MAX_COURSEWORK])
    spoken = tuple(f"{x.name} ({x.proficiency})" if x.proficiency else x.name for x in candidate.languages)
    scored_projects = sorted(
        (
            (-_score(" ".join((p.name, p.description or "", *p.highlights)), wanted), i, p)
            for i, p in enumerate(candidate.projects)
            if p.highlights or p.description
        ),
        key=lambda r: r[:2],
    )
    projects = tuple(
        EvidenceProject(name=p.name, highlights=tuple(p.highlights[:3]), tagline=p.description or None)
        for _, _, p in scored_projects[:MAX_PROJECTS]
    )
    return TailoringFacts(
        header=header, education=education, positions=chosen, skills=tuple(s.name for s in ordered),
        skill_lines=skill_lines, projects=projects, certifications=credentials,
        summary=candidate.professional_summary or "", coursework=coursework, contact=contact,
        skill_groups=skill_groups, spoken_languages=spoken, skills_zero_fill=len(fill),
    )  # fmt: skip


def render_resume(evidence: TailoringFacts, parts: ResumeParts) -> str:
    """Compose the résumé: model text only inside the summary and bullets of known positions."""
    bullets = {p.position_id: p.bullets for p in parts.positions}
    c = evidence.contact
    lines = []
    if c:
        lines += [f"# {c.name}", " | ".join(x for x in (c.city, c.phone, c.email, *c.links) if x)]
    lines += ["", "## Summary", parts.summary.strip()]
    if evidence.skills:
        lines += ["", "## Skills", *(evidence.skill_lines or (", ".join(evidence.skills),))]
    lines += ["", "## Experience"]
    for position in evidence.positions:
        where = f", {position.location}" if position.location else ""
        lines.append(f"**{position.title}**, {position.company}{where} ({position.dates})")
        lines += [f"- {b.strip()}" for b in bullets.get(position.position_id, ())[:MAX_HIGHLIGHTS]]
    if evidence.projects:
        lines += ["", "## Projects"]
        for project in evidence.projects:
            lines += [
                f"**{' — '.join(x for x in (project.name, project.tagline) if x)}**",
                *(f"- {h}" for h in project.highlights),
            ]
    if evidence.certifications:
        lines += ["", "## Certifications"]
        lines += [", ".join(x for x in (r.name, r.issuer, r.date) if x) for r in evidence.certifications]
    edu = [*evidence.education]
    if evidence.coursework:
        edu.append("Coursework: " + ", ".join(evidence.coursework))
    if evidence.spoken_languages:
        edu.append("Languages: " + ", ".join(evidence.spoken_languages))
    if edu:
        lines += ["", "## Education", *edu]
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
