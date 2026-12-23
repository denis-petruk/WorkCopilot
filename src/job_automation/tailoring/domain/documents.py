"""Pure tailoring rules: evidence selection, résumé rendering and deterministic factuality and length flags.

Python renders employers, titles, dates, education and contact lines from confirmed facts; the model only
writes the summary, per-position bullets and the letter, so those text parts are all that can carry invention.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Final, Literal

from job_automation.candidate.domain.dates import parse_iso_partial_date
from job_automation.candidate.domain.models import (
    Candidate,
    Credential,
    Education,
    Location,
    Position,
    Project,
    plausible_person_name,
)
from job_automation.jobs.domain.models import DomainModel, Job, JobPostingFacts, JobRequirements
from job_automation.jobs.domain.policies import normalize_label
from job_automation.shared.egress import has_placeholder
from job_automation.shared.errors import DomainError
from job_automation.skills.domain.models import CandidateSkill

MAX_POSITIONS = 4
MAX_HIGHLIGHTS = 4
MAX_FACT_HIGHLIGHTS = 8
MAX_PROJECTS = 2
MAX_SKILLS = 60  # a bound on a runaway profile, not an editorial cut
MAX_CERTS = 3
MAX_COURSEWORK = 6
MAX_RESUME_LINES = 60
# What a reader needs: an opening, three or four concrete sentences and a close come to about 90 words; with less
# the letter says nothing. Above about 400 it no longer fits one screen or page. A higher floor made a short work
# history pad and repeat itself.
LETTER_WORDS: Final = (60, 400)
_POSTING_CAP: Final = 2_200
_FACTS_CAP: Final = 9_000
FACTS_FLOOR_PER_POSITION: Final = 2
_CLICHES = (
    "passionate", "leverage", "synergy", "i am confident that", "grounded in", "drive impact",
    "cutting-edge", "fast-paced", "i am writing to apply",
    "although i have not", "although i haven't", "i do not have experience", "i don't have experience",
)  # fmt: skip
_NUMBER = re.compile(r"\d[\d,.]*%?")
_WORD = re.compile(r"[a-z0-9+#.]{2,}")
_SHORT_SKILLS = frozenset({"go", "c#", "ml", "ai"})
_TECH = (
    "python java javascript typescript c# c++ .net node.js ruby rust kotlin swift php scala sql react angular vue "
    "django flask fastapi spring docker kubernetes terraform ansible jenkins aws azure gcp postgresql postgres "
    "mysql mongodb redis kafka rabbitmq elasticsearch graphql git linux spark hadoop airflow pandas numpy "
    "tensorflow pytorch snowflake tableau excel salesforce jira grafana prometheus nginx"
).split()
_DONE = ("completed", "graduated", "earned", "obtained", "received", "hold", "holds")
_DEGREE = ("degree", "bachelor", "bachelors", "master", "masters", "msc", "bsc", "mba", "phd", "diploma")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
RESUME_RENDERER_VERSION: Final[str] = "resume-render-v8"
# v11: code writes the opening and closing and repairs the letter; no contact header in requests.
TAILORING_VERSION: Final[str] = "tailoring-draft-v16"
# Group -> (words that mark a profile's own category as this group, skills that belong to it); printed in this order.
_GROUP_TABLE: Final[Mapping[str, tuple[tuple[str, ...], tuple[str, ...]]]] = {
    "Languages": (("language", "programming"), ("python", "java", "kotlin", "go", "c#", "typescript", "javascript")),
    "Backend & APIs": (
        ("backend", "back-end", "api", "server"),
        ("rest", "graphql", "fastapi", "django", "spring", "flask", "asp.net core", ".net", ".net core",
         "entity framework"),
    ),
    "Frontend": (
        ("frontend", "front-end", "ui", "web"),
        ("react", "vue", "vue.js", "angular", "html", "html5", "css", "css3"),
    ),
    "Cloud & DevOps": (
        ("cloud", "devops", "infra", "ci/cd", "platform"),
        ("aws", "azure", "gcp", "docker", "kubernetes", "terraform", "azure app service", "github",
         "github actions", "ci/cd", "git"),
    ),
    "Testing": (("test", "qa", "quality"), ("pytest", "junit", "xunit", "nunit", "mstest", "tdd")),
    "Databases": (
        ("database", "data", "storage", "warehouse", "sql"),
        ("db", "sql", "postgresql", "mysql", "redis", "mongodb", "sqlite", "t-sql", "sql server", "ssis", "ssms"),
    ),
    "Data & BI": ((), ("power bi", "tableau", "excel")),
    "Other": ((), ()),
}  # fmt: skip
_SKILL_GROUPS: Final = {skill: group for group, (_, skills) in _GROUP_TABLE.items() for skill in skills}
_JUNK_SKILLS = frozenset({"skill", "skills"})
_ORG = re.compile(r"\b(?:[Aa]t|[Ff]or|[Ww]ith|[Ff]rom)\s+([A-Z][\w&.-]*(?:\s+[A-Z][\w&.-]*)*)")
_EDU_END = re.compile(r"^(?P<name>.*?)\s*\((?P<exp>expected\s+)?(?P<end>\d{4}(?:-\d{2}(?:-\d{2})?)?)\)$")


class TailoringError(DomainError):
    """The candidate or posting cannot produce documents."""


class EvidencePosition(DomainModel):
    position_id: str
    company: str
    title: str
    dates: str
    highlights: tuple[str, ...]
    location: str | None = None
    employment_type: str | None = None


class EvidenceProject(DomainModel):
    name: str
    highlights: tuple[str, ...]
    tagline: str | None = None
    tech_stack: str | None = None


class EvidenceHeader(DomainModel):
    name: str
    city: str | None = None
    region: str | None = None
    country: str | None = None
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
    details: tuple[str, ...] = ()
    requirement_lines: tuple[str, ...] = ()
    asks: tuple[str, ...] = ()


class BriefFact(DomainModel):
    fact_id: str
    position_id: str | None
    text: str


class ModelBrief(DomainModel):
    posting: str
    facts: str
    fact_ids: tuple[str, ...]
    items: tuple[BriefFact, ...] = ()
    dropped: int
    facts_dropped: int = 0
    skills_zero_fill: int = 0
    positions: tuple[tuple[str, str, str], ...] = ()
    """(P-label, evidence position id, "title at company") for each evidence position, by index."""


@dataclass(frozen=True, slots=True)
class CredentialStatus:
    name: str
    end: str | None
    expected: bool


@dataclass(frozen=True, slots=True)
class DatedEntity:
    name: str
    org: str
    aliases: tuple[str, ...]
    start: date | None
    end: date | None


@dataclass(frozen=True, slots=True)
class ProjectFact:
    name: str
    text: str


@dataclass(frozen=True, slots=True)
class Grounding:
    allowed: str
    terms: frozenset[str]
    exempt: tuple[str, ...]
    expected: tuple[CredentialStatus, ...]
    company: str
    kin: Mapping[str, frozenset[str]] = field(default_factory=dict)
    employers: frozenset[str] = frozenset()
    positions: tuple[DatedEntity, ...] = ()
    projects: tuple[ProjectFact, ...] = ()
    posting: str = ""
    """Posting text only: the sole source for commute claims (never posting instructions)."""
    asks: tuple[str, ...] = ()
    """Required and preferred skills the posting states in its own words, in its order."""
    today: date | None = None


_OFFER_CUES: Final = re.compile(
    r"\b(?:benefits?|salary|salaries|pay|per hour|pension|dental|vacation|equal opportunity|eeo|"
    r"accommodations?|diversity)\b|\$",
    re.IGNORECASE,
)


def is_offer_line(text: str) -> bool:
    """True for compensation, benefits and equal-opportunity text the writer must never see (D3)."""
    return _OFFER_CUES.search(text.casefold()) is not None


def _place_and_mode(posting: JobPostingFacts) -> tuple[str, str]:
    where = posting.location
    place = ", ".join(p for p in (where.city, where.region) if p) if where else ""
    mode = getattr(posting, "work_mode", None)
    label = mode.capitalize() if isinstance(mode, str) and mode else ""
    remote_codes = getattr(posting, "remote_country_codes", ()) or ()
    if mode == "remote" and remote_codes:
        label = f"Remote ({', '.join(remote_codes[:5])})"
    return place, label


def _writer_lines(lines: Iterable[str]) -> tuple[str, ...]:
    """Distinct lines with offer text left out."""
    seen: dict[str, str] = {}
    for line in lines:
        text = " ".join(line.split())
        if text and not is_offer_line(text):
            seen.setdefault(text.casefold(), text)
    return tuple(seen.values())


def _term_names(reqs: JobRequirements, importance: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(t.name for g in reqs.professional if g.importance == importance for t in g.terms))


def _experience_and_degrees(job: Job, reqs: JobRequirements) -> list[str]:
    years = [e.evidence.quote for e in reqs.experience]
    if not years and job.asks.min_years:
        years = [f"{job.asks.min_years:g}+ years of experience"]
    degrees = [a.value for a in reqs.administrative if a.kind == "degree"]
    return [*years, *(degrees or ([job.asks.degree] if job.asks.degree else []))]


def posting_brief(job: Job, reqs: JobRequirements) -> PostingBrief:
    """Model-facing posting summary from extracted fields only (no benefits, EEO or pay text)."""
    place, mode = _place_and_mode(job.posting)
    asks = job.asks
    group_quotes = (g.evidence.quote for g in reqs.professional if g.importance == "required")
    return PostingBrief(
        title=job.posting.title,
        company_line=", ".join(p for p in (job.posting.company, place, mode) if p),
        must_haves=_term_names(reqs, "required"),
        nice_to_haves=_term_names(reqs, "preferred"),
        duties=_writer_lines(asks.duties or group_quotes),
        details=_writer_lines(_experience_and_degrees(job, reqs)),
        requirement_lines=_writer_lines(asks.requirement_lines),
        asks=_writer_lines(n.line for n in asks.non_skill),
    )


def brief_words(job: Job, reqs: JobRequirements) -> frozenset[str]:
    """Content words of the posting's requirement lines and duties; falls back to ``relevance_words``."""
    asks = job.asks
    lines = (*asks.requirement_lines, *asks.duties)
    if not lines:
        return relevance_words(reqs)
    return frozenset(set().union(*(_words(t) for t in lines)))


def fact_score(text: str, terms: frozenset[str], words: frozenset[str]) -> int:
    """Relevance of one fact: 2 per catalog term hit plus one per shared content word (D4)."""
    return 2 * sum(1 for t in terms if has_word(t, text)) + _score(text, words)


@dataclass(frozen=True, slots=True)
class _Fact:
    """One candidate line for the writer. Only position facts have a ``heading`` and an ``owner`` label."""

    kind: Literal["position", "project", "cert", "course", "summary"]
    text: str
    heading: str = ""
    owner: str | None = None


def _render_facts(facts: Sequence[_Fact], kept: Sequence[int], skills: Sequence[str]) -> str:
    """The numbered facts, with the skills line between the positions and everything else."""
    out: list[str] = []
    last = ""
    placed = False
    for n, i in enumerate(kept, 1):
        fact = facts[i]
        if fact.heading and fact.heading != last:
            out.append(fact.heading)
        last = fact.heading
        if fact.owner is None and not placed:
            out.extend(skills)
            placed = True
        out.append(f"F{n}: {fact.text}")
    if not placed:
        out.extend(skills)
    return "\n".join(out)


def _keep_within_cap(facts: Sequence[_Fact], scores: Sequence[int], skills: Sequence[str]) -> list[int]:
    """Indexes of the facts that fit ``_FACTS_CAP``; the lowest-ranked whole facts go first."""

    def rank(i: int) -> tuple[int, int]:
        return scores[i], -i

    kept = list(range(len(facts)))
    pins: set[int] = set()  # the best certificate and course, and the summary, always stay
    for kind in ("cert", "course", "summary"):
        if same := [i for i in kept if facts[i].kind == kind]:
            pins.add(max(same, key=rank))

    def floored(i: int) -> bool:
        """A position fact is protected while its role still holds FACTS_FLOOR_PER_POSITION facts."""
        owner = facts[i].owner
        return owner is not None and sum(facts[k].owner == owner for k in kept) <= FACTS_FLOOR_PER_POSITION

    while kept and len(_render_facts(facts, kept, skills)) > _FACTS_CAP:
        pool = [i for i in kept if i not in pins and not floored(i)]
        if not pool:  # only pinned or floor-protected facts left: D3 forbids cutting them (brief may exceed cap)
            break
        kept.remove(min(pool, key=rank))
    return kept


def _fit_posting(posting: PostingBrief) -> tuple[str, int]:
    """The posting text within ``_POSTING_CAP`` and how many items were left out of it."""
    must, nice = list(posting.must_haves), list(posting.nice_to_haves)
    details = list(posting.details)
    req_lines, duties, asks = (
        [f"- {x}" for x in lines] for lines in (posting.requirement_lines, posting.duties, posting.asks)
    )

    def render() -> str:
        out = [f"{posting.title} - {posting.company_line}"[:_POSTING_CAP], *details]
        out += ["Must have: " + ", ".join(must)] if must else []
        out += [*req_lines, *duties, *asks]
        return "\n".join(out + (["Nice to have: " + ", ".join(nice)] if nice else []))

    # D16: nice terms go first, then whole lines from the end, then must terms and details.
    dropped = 0
    text = render()
    while len(text) > _POSTING_CAP:
        bucket = next((b for b in (nice, asks, duties, req_lines, must, details) if b), None)
        if bucket is None:
            break
        bucket.pop()
        dropped += 1
        text = render()
    return text, dropped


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
        """Everything the model may use: no contact, birth date or other personal fields, and no internal id."""
        rows = [
            f"{p.title} at {p.company} ({p.dates})\n" + "\n".join(f"- {h}" for h in p.highlights)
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

    def _ranked_facts(self) -> list[_Fact]:
        facts = [
            _Fact("position", h, f"[{position_label(i)}] {p.title} at {p.company} ({p.dates})", position_label(i))
            for i, p in enumerate(self.positions)
            for h in p.highlights
        ]
        facts += [_Fact("project", f"Project {p.name}: {h}") for p in self.projects for h in p.highlights]
        facts += [
            _Fact("cert", f"Cert {c.name}: {', '.join(x for x in (c.issuer, c.date, c.description) if x)}")
            for c in self.certifications
        ]
        facts += [_Fact("course", t) for t in self.coursework]
        return facts + ([_Fact("summary", self.summary)] if self.summary else [])

    def model_brief(
        self, posting: PostingBrief, *, terms: frozenset[str] = frozenset(), words: frozenset[str] = frozenset()
    ) -> ModelBrief:
        """Capped posting and ranked ``F1..Fn`` fact blocks; whole lowest-ranked items are dropped, never cut."""
        facts = self._ranked_facts()
        skills = [f"Skills: {', '.join(self.skills)}"] if self.skills else []
        kept = _keep_within_cap(facts, [fact_score(f.text, terms, words) for f in facts], skills)
        text, posting_dropped = _fit_posting(posting)
        facts_dropped = len(facts) - len(kept)
        return ModelBrief(
            posting=text,
            facts=_render_facts(facts, kept, skills),
            fact_ids=tuple(f"F{n}" for n in range(1, len(kept) + 1)),
            dropped=facts_dropped + posting_dropped,
            facts_dropped=facts_dropped,
            items=tuple(
                BriefFact(fact_id=f"F{n}", position_id=facts[i].owner, text=facts[i].text)
                for n, i in enumerate(kept, 1)
            ),
            skills_zero_fill=self.skills_zero_fill,
            positions=tuple(
                (position_label(i), p.position_id, f"{p.title} at {p.company}") for i, p in enumerate(self.positions)
            ),
        )

    def full_text(self) -> str:
        certs = (" ".join(p for p in (c.name, c.issuer, c.date, c.description) if p) for c in self.certifications)
        links = self.contact.links if self.contact else ()
        return "\n".join((self.model_text(), *self.header, *links, *certs))

    def credential_status(self, today: date) -> tuple[CredentialStatus, ...]:
        """Education rows that carry an end date; expected when marked so or ending after ``today``."""
        out: list[CredentialStatus] = []
        for row in self.education:
            match = _EDU_END.match(row)
            if match is None:
                continue
            end = match.group("end")
            expected = match.group("exp") is not None or end > today.isoformat()[: len(end)]
            out.append(CredentialStatus(name=match.group("name"), end=end, expected=expected))
        return tuple(out)


_WRITER_EMPHASIS = re.compile(r"(?<![\w*])\*\*(?=\S)([^*\n]+?)(?<=\S)\*\*(?![\w*])")


def writer_prose(text: str) -> str:
    """Use the same plain words for rendering and grounding; do not guess at ambiguous markup."""
    if "**" not in text:
        return text
    plain = _WRITER_EMPHASIS.sub(r"\1", text)
    if "**" in plain:
        raise TailoringError("tailoring:ambiguous_markup")
    return plain


_RULE = re.compile(r"\s*(?:[*_-]\s*){3,}")
_LINE_MARK = re.compile(r"\s*(#{1,6}|[-*+•])\s+")


def preview_lines(text: str) -> list[tuple[Literal["heading", "strong", "item", "text"], str]]:
    """The document as a person reads it: what each line is, and its words without any markup."""
    out: list[tuple[Literal["heading", "strong", "item", "text"], str]] = []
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


class FactBullet(DomainModel):
    fact_id: str
    text: str


class PositionBullets(DomainModel):
    position_id: str
    bullets: tuple[FactBullet, ...]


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
    basis: str | None = None  # the résumé review it was written from; unknown counts as outdated

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()


class DocumentPair(DomainModel):
    job_id: str
    resume: Document
    letter: Document


GateOutcome = Literal["passed", "revised", "parked"]
# The hard flags and the revision text each one sends to the writer.
_GATE_ADVICE: Final[Mapping[str, str]] = {
    "placeholder_in_output": "remove bracketed placeholders such as a name or email slot; write no contact details.",
    "letter_length": f"keep the letter between {LETTER_WORDS[0]} and {LETTER_WORDS[1]} words.",
    "gap_admission": (
        "remove sentences that apologise for or admit a gap in experience or background;"
        " state only what the candidate has done."
    ),
    "project_attribution": "do not credit a personal project to an employer or position it was not done in.",
    "date_mismatch": "dates and durations must match the stored position or program dates.",
    "unsupported_employer": "name only employers that appear in the candidate facts.",
    "status_mismatch": "credential status (completed or expected) must match the candidate facts.",
    "ownership_mismatch": "describe only the integration or use shown in the facts, not original creation.",
    "unsupported_summary": "remove any summary claim about tools or numbers not in the candidate's facts.",
    "commute_unconfirmed": (
        "remove claims about remote, hybrid, on-site or relocation work that the posting does not state."
    ),
}
HARD_FLAGS: Final = frozenset(_GATE_ADVICE)


def letter_delta_feedback(words: int, lo: int, hi: int) -> str:
    """Revision text for a letter outside [lo, hi] words, with the signed word change to reach the range."""
    delta = f"+{lo - words}" if words < lo else f"-{words - hi}"
    return (
        f"letter_length: the letter has {words} words; keep it between {lo} and {hi} words ({delta} words needed)."
    )


def hard_flags(flags: Iterable[str]) -> tuple[str, ...]:
    return tuple(sorted(set(flags) & HARD_FLAGS))


def gate_feedback(flags: Sequence[str]) -> str:
    return "\n".join(f"{f}: {_GATE_ADVICE[f]}" for f in hard_flags(flags))


@dataclass(frozen=True, slots=True)
class BulletDrop:
    position: str
    index: int
    reason: Literal["bullet_dropped", "position_fallback"]


@dataclass(frozen=True, slots=True)
class WriterRaw:
    draft: Mapping[str, object]
    revision: Mapping[str, object] | None
    bullet_drops: tuple[BulletDrop, ...]


@dataclass(frozen=True, slots=True)
class GateResult:
    pair: DocumentPair
    outcome: GateOutcome
    resume_flags: tuple[str, ...]
    letter_flags: tuple[str, ...]
    hard: tuple[str, ...]
    """PD4: hard flags that survived the gate; non-empty only when outcome is parked."""
    gate_calls: int  # 0 | 1
    raw: WriterRaw | None  # None on digest-cache hit
    facts_dropped: int | None = None  # facts the brief left out; None only if never carried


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


def date_label(raw: str, current: bool) -> str:
    """Résumé date as stored: "Mar 2025" for year-month, the bare year for year-only, "Present" when current."""
    if current:
        return "Present"
    parsed = parse_iso_partial_date(raw or None)
    if not parsed.year:
        return ""
    return f"{_MONTHS[parsed.month - 1]} {parsed.year}" if parsed.month else str(parsed.year)


def position_label(index: int) -> str:
    return f"P{index + 1}"


def normalize_position_id(raw: str, brief: ModelBrief) -> str | None:
    """Resolve a model-returned position id to a P-label: exact label, bracket/case form, then "title at company".

    Pure and bounded; None when nothing matches (the caller then tries the fact's owner, then falls back)."""
    text = raw.strip()
    labels = {label for label, _, _ in brief.positions}
    if text in labels:
        return text
    key = text.strip("[] ").casefold()
    for label, evidence_id, _ in brief.positions:
        if key in (label.casefold(), evidence_id.casefold()):
            return label
    for label, _, name in brief.positions:
        if key == name.casefold():
            return label
    return None


def normalise_skill_name(name: str) -> str:
    return " ".join(name.casefold().split())


_SKILL_ALIASES: Final[dict[str, str]] = {"microsoft azure": "Azure", "ms azure": "Azure", "azure cloud": "Azure"}


def canonical_skill_alias(name: str) -> str:
    """Map a known alias to its canonical skill label so one skill is printed once; unknown names pass through."""
    return _SKILL_ALIASES.get(normalise_skill_name(name), name)


def skill_group(name: str, source_category: str | None) -> str:
    if source_category and source_category != "Other" and source_category in _GROUP_TABLE:
        return source_category
    if source_category:
        low = source_category.casefold()
        for group, (hints, _) in _GROUP_TABLE.items():
            if any(h in low for h in hints):
                return group
    return _SKILL_GROUPS.get(normalise_skill_name(name.split(" (", 1)[0]), "Other")


def _month(value: str | None) -> date | None:
    parsed = parse_iso_partial_date(value)
    return date(parsed.year, parsed.month or 1, 1) if parsed.year else None


def _score(text: str, words: set[str] | frozenset[str]) -> int:
    return len(_words(text) & words)


def _words(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.casefold()) if len(w) >= 3 or w in _SHORT_SKILLS}


def format_place(city: str | None, region: str | None, country: str | None) -> str | None:
    """Résumé place per D6: City, Region, City, Country (as stored), City, or None."""
    city_s, region_s, country_s = (v.strip() if v else "" for v in (city, region, country))
    if city_s and region_s:
        return f"{city_s}, {region_s}"
    if city_s and country_s:
        return f"{city_s}, {country_s}"
    return city_s or None


_STATUS_RE = re.compile(
    r"\b(?:co-?op|internship|interns?|work term|work-integrated learning|enrol(?:l)?ment|enrolled|program)\b"
)
_STATUS_QUALIFIERS = ("currently", "enrolled in", "completed")
_STATUS_DATE = re.compile(
    r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s*\d{4}\b"
    r"|\b(?:spring|summer|fall|autumn|winter)\b|\b\d{4}\b",
)
_ACTION_VERBS = frozenset(
    "built developed led reduced designed delivered implemented created managed improved increased automated "
    "launched wrote analyzed analysed owned drove achieved supported maintained migrated optimized optimised "
    "established coordinated mentored trained presented resolved shipped deployed refactored tested".split()
)


def is_status_only_highlight(text: str) -> bool:
    """D4, fail-open: True only for a short status line (co-op, internship, enrolment) with no metric or action verb."""
    low = " ".join(text.casefold().split())
    for qualifier in _STATUS_QUALIFIERS:
        if low.startswith(qualifier + " "):
            low = low[len(qualifier) + 1 :]
            break
    body = " ".join(_STATUS_DATE.sub(" ", low).replace("(", " ").replace(")", " ").replace(",", " ").split())
    words = body.split()
    if not words or len(words) > 12 or any(ch.isdigit() for ch in body):
        return False
    if not _STATUS_RE.search(body):
        return False
    return not any(w.strip(".;:") in _ACTION_VERBS for w in words)


_TAG_ALIASES: Final[Mapping[str, tuple[str, ...]]] = {"Co-op": ("co-op", "coop"), "Internship": ("intern",)}


def _title_carries_tag(title: str, tag: str) -> bool:
    """F5: a title already saying co-op/coop (or intern) carries the tag once."""
    return any(alias in title.casefold() for alias in _TAG_ALIASES[tag])


def employment_tag(employment_type: str | None) -> str | None:
    """D5: the résumé tag for a co-op or internship position, else None."""
    low = (employment_type or "").casefold()
    return next((tag for tag, aliases in _TAG_ALIASES.items() if any(a in low for a in aliases)), None)


def _candidate_name(candidate: Candidate) -> str:
    info = candidate.personal_info
    parts = [p for p in (info.preferred_name or info.first_name, info.last_name) if p]
    if not parts:
        raise TailoringError("tailoring:name_missing")
    if not all(plausible_person_name(p) for p in parts):
        raise TailoringError("tailoring:name_invalid")
    return " ".join(parts)


def _position_place(where: Location | Literal["remote"] | None) -> str | None:
    if where == "remote":
        return "Remote"
    return format_place(where.city, where.region, where.country) if where else None


def _evidence_position(company: str, position: Position, current: bool, wanted: set[str]) -> EvidencePosition:
    """One position with its highlights ordered by fit with the posting."""
    dates = (date_label(position.start_date or "", False), date_label(position.end_date or "", current))
    kept = [h for h in position.highlights if not is_status_only_highlight(h)]
    by_fit = sorted(enumerate(kept), key=lambda r: (-_score(r[1], wanted), r[0]))
    return EvidencePosition(
        position_id=position.position_id, company=company, title=position.title,
        dates=" – ".join(p for p in dates if p),
        highlights=tuple(h for _, h in by_fit[:MAX_FACT_HIGHLIGHTS]), location=_position_place(position.location),
        employment_type=position.employment_type,
    )  # fmt: skip


def _select_positions(candidate: Candidate, wanted: set[str]) -> tuple[EvidencePosition, ...]:
    """Current roles first, then the newest."""
    ranked: list[tuple[bool, str, EvidencePosition]] = []
    for employment in candidate.employment:
        for position in employment.positions:
            if not position.highlights:
                continue
            current = not position.end_date and position.is_current is not False
            item = _evidence_position(employment.company, position, current, wanted)
            ranked.append((current, position.start_date or "", item))
    ranked.sort(key=lambda r: r[:2], reverse=True)
    return tuple(item for *_, item in ranked[:MAX_POSITIONS])


def _rank_skills(candidate: Candidate, wanted: set[str], used: set[str]) -> tuple[list[CandidateSkill], int]:
    """Skills the posting asks for, then skills the chosen work shows, then the rest; and how many are the rest.

    Every confirmed skill is printed, asked ones first: a reader notices a missing one, not a longer line."""

    def fit(name: str, words: set[str]) -> int:
        return _score(name, words) + (normalize_label(name) in words)

    clean = [s for s in candidate.skills if normalize_label(s.name) not in _JUNK_SKILLS]
    scored = [(fit(s.name, wanted), fit(s.name, used), i, s) for i, s in enumerate(clean)]
    chosen = sorted(scored, key=lambda r: (not r[0], -r[0], 0 if r[0] else -r[1], r[2]))[:MAX_SKILLS]
    return [s for *_, s in chosen], sum(1 for asked, shown, *_ in chosen if not asked and not shown)


def _group_skills(skills: Iterable[CandidateSkill]) -> tuple[tuple[str, tuple[str, ...]], ...]:
    buckets: dict[str, list[str]] = {g: [] for g in _GROUP_TABLE}
    seen: set[str] = set()
    for skill in skills:
        label = canonical_skill_alias(skill.name)
        norm = normalise_skill_name(label)
        if norm not in seen:
            seen.add(norm)
            buckets[skill_group(label, skill.source_category)].append(label)
    return tuple((g, tuple(names)) for g, names in buckets.items() if names)


def _contact(candidate: Candidate, name: str) -> tuple[EvidenceHeader, tuple[str, ...]]:
    """The contact block and the two header lines made from it."""
    info = candidate.personal_info
    where = info.location
    city, region, country = (where.city, where.region, where.country) if where else (None, None, None)
    contact = EvidenceHeader(
        name=name, city=city, region=region, country=country, phone=info.phone_number, email=info.email,
        links=tuple(link.url for link in candidate.links),
    )  # fmt: skip
    place = format_place(city, region, country) or ""
    second = " | ".join(p for p in (info.email, info.phone_number, place) if p)
    return contact, tuple(p for p in (name, second) if p)


def _education_line(education: Education) -> str:
    """One row per programme; ``_EDU_END`` reads the trailing date back."""
    parts = (education.credential, education.program, education.institution, education.location)
    line = ", ".join(p for p in parts if p)
    if not education.end_date:
        return line
    expected = "expected " if education.end_date_status == "expected" else ""
    return f"{line} ({expected}{education.end_date})"


def _select_credentials(candidate: Candidate, wanted: set[str]) -> tuple[EvidenceCredential, ...]:
    def score(c: Credential) -> int:
        return _score(" ".join(p for p in (c.name, c.issuer, c.description) if p), wanted)

    return tuple(
        EvidenceCredential(
            name=c.name, issuer=c.issuer, date=date_label(c.date or "", False), description=c.description
        )
        for c in sorted(candidate.credentials, key=lambda c: -score(c))[:MAX_CERTS]
    )


def _select_projects(candidate: Candidate, wanted: set[str]) -> tuple[EvidenceProject, ...]:
    def score(p: Project) -> int:
        return _score(" ".join((p.name, p.description or "", *p.highlights)), wanted)

    described = [p for p in candidate.projects if p.highlights or p.description]
    return tuple(
        EvidenceProject(
            name=p.name, highlights=tuple(p.highlights[:3]), tagline=p.description or None, tech_stack=p.tech_stack
        )
        for p in sorted(described, key=lambda p: -score(p))[:MAX_PROJECTS]
    )


def select_evidence(candidate: Candidate, terms: Iterable[str]) -> TailoringFacts:
    """Rank confirmed positions and skills by overlap with the posting's terms; deterministic, no model."""
    if candidate.intake_status != "ready":
        raise TailoringError("tailoring:candidate_not_ready")
    wanted = set().union(*(_words(t) for t in terms)) if terms else set()
    contact, header = _contact(candidate, _candidate_name(candidate))
    positions = _select_positions(candidate, wanted)
    shown = [h for p in positions for h in p.highlights[:MAX_HIGHLIGHTS] if _score(h, wanted)]
    skills, zero_fill = _rank_skills(candidate, wanted, set().union(*(_words(h) for h in shown)))
    groups = _group_skills(skills)
    coursework = sorted((c for e in candidate.education for c in e.coursework), key=lambda c: -_score(c, wanted))
    return TailoringFacts(
        header=header, contact=contact, positions=positions,
        education=tuple(_education_line(e) for e in candidate.education),
        skills=tuple(s.name for s in skills), skill_groups=groups,
        skill_lines=tuple(f"{g}: {', '.join(names)}" for g, names in groups), skills_zero_fill=zero_fill,
        projects=_select_projects(candidate, wanted), certifications=_select_credentials(candidate, wanted),
        summary=candidate.professional_summary or "", coursework=tuple(coursework[:MAX_COURSEWORK]),
        spoken_languages=tuple(
            f"{x.name} ({x.proficiency})" if x.proficiency else x.name for x in candidate.languages
        ),
    )  # fmt: skip


def _one_line(text: str | None) -> str:
    return " ".join((text or "").split())


def format_credential_line(credential: EvidenceCredential) -> str:
    """Name — Issuer, Date: description; absent parts omitted, whitespace collapsed, no trailing ':' or ','."""
    head = _one_line(credential.name)
    right = ", ".join(x for x in (_one_line(credential.issuer), _one_line(credential.date)) if x)
    line = f"{head} — {right}" if right else head
    description = _one_line(credential.description)
    return f"{line}: {description}" if description else line


_ISO_IN_PARENS: Final = re.compile(r"\((?P<expected>expected )?(?P<date>\d{4}-\d{2}(?:-\d{2})?)\)")


def without_contact_header(text: str) -> str:
    """A rendered résumé from its first section on: the name, contact and link header never reaches a model."""
    if not text.startswith("# "):
        return text
    start = text.find("\n## ")
    return text[start + 1 :] if start >= 0 else ""


def _experience_lines(evidence: TailoringFacts, parts: ResumeParts) -> list[str]:
    bullets = {p.position_id: p.bullets for p in parts.positions}
    lines: list[str] = []
    for position in evidence.positions:
        where = f", {position.location}" if position.location else ""
        title = position.title
        tag = employment_tag(position.employment_type)
        if tag and not _title_carries_tag(title, tag):
            title = f"{title} ({tag})"
        lines.append(f"**{title}**, {position.company}{where} ({position.dates})")
        kept = [b for b in bullets.get(position.position_id, ()) if not is_status_only_highlight(b.text)]
        lines += [f"- {separate_thousands(writer_prose(b.text).strip())}" for b in kept[:MAX_HIGHLIGHTS]]
    return lines


def _project_lines(project: EvidenceProject) -> list[str]:
    about = _one_line(project.tagline).replace("**", "")
    short = about if len(about.split()) <= 6 else ""  # a sentence does not belong in the heading
    title = f"**{' — '.join(x for x in (project.name.replace('**', ''), short) if x)}**"
    # An older profile may hold the description's first line after the stack: stop at the sentence end.
    stack = re.split(r"\.(?:\s|$)", _one_line(project.tech_stack))[0]
    said = project.highlights or (() if short or not about else (about,))
    return [f"{title} · {stack}" if stack else title, *(f"- {h}" for h in said)]


def _education_lines(evidence: TailoringFacts) -> list[str]:
    lines = [
        _ISO_IN_PARENS.sub(lambda m: f"({m['expected'] or ''}{date_label(m['date'], False)})", row)
        for row in evidence.education
    ]
    if evidence.coursework:
        lines.append("Coursework: " + ", ".join(evidence.coursework))
    return lines


def _section(title: str, rows: Sequence[str]) -> list[str]:
    return ["", f"## {title}", *rows] if rows else []


def render_resume(evidence: TailoringFacts, parts: ResumeParts) -> str:
    """Compose the résumé: model text only inside the summary and bullets of known positions."""
    lines = []
    if c := evidence.contact:
        place = format_place(c.city, c.region, c.country)
        lines += [f"# {c.name}", " | ".join(x for x in (place, c.phone, c.email, *c.links) if x)]
    summary = writer_prose(parts.summary).strip()
    lines += _section("Summary", [summary] if summary else [])
    if evidence.skills:
        lines += _section("Skills", evidence.skill_lines or (", ".join(evidence.skills),))
    lines += ["", "## Experience", *_experience_lines(evidence, parts)]
    lines += _section("Projects", [line for p in evidence.projects for line in _project_lines(p)])
    lines += _section("Certifications", [format_credential_line(c) for c in evidence.certifications])
    lines += _section("Education", _education_lines(evidence))
    if evidence.spoken_languages:
        lines += _section("Languages", [" · ".join(_one_line(x) for x in evidence.spoken_languages)])
    return "\n".join(lines)


_ALIASES: Final = tuple(
    (re.compile(pattern, re.IGNORECASE), name)
    for pattern, name in (
        (r"\bk8s\b", "Kubernetes"),
        (r"(?<![\w.+#-])JS(?!\w)", "JavaScript"),
        (r"(?<![\w.+#-])TS(?![\w/])", "TypeScript"),
        (r"\bpostgres\b", "PostgreSQL"),
        (r"\bgolang\b", "Go"),
    )
)
_PERCENT: Final = re.compile(r"(\d)\s*(?:percent\b|per cent\b|pct\b)", re.IGNORECASE)
_GO: Final = re.compile(r"(?<![\w+#.])Go(?![\w+#-]|\.\w)")  # "go to market" is not the language


_THOUSANDS: Final = re.compile(r"(?<=\d),(?=\d{3}\b)")
# A bare count of four or more digits; 1900-2099 is read as a year and left alone.
_LONG_NUMBER: Final = re.compile(r"(?<![\w.,#/-])(?!(?:19|20)\d\d(?!\d))\d{4,9}(?![\w/-]|[.,]\d)")


def separate_thousands(text: str) -> str:
    """12000 as a reader writes it, 12,000."""
    return _LONG_NUMBER.sub(lambda m: f"{int(m[0]):,}", text)


_IRREGULAR: Final = {"built": "build", "wrote": "write", "written": "write", "ran": "run", "grew": "grow",
                     "grown": "grow", "led": "lead", "made": "make"}  # fmt: skip
# Words that hold a sentence together and claim nothing. Anything else has to be in the confirmed facts.
_FRAMING: Final = (
    "have has had am also experience experienced role work worked working current currently both where which while "
    "project own named called include includes including skills skill education year years now additionally software "
    "background during each then there these those this that in on how use uses"
)


def _roots(text: str) -> frozenset[str]:
    words = re.sub(r"[a-z]+", lambda m: _IRREGULAR.get(m[0], m[0]), _canonical(text).casefold())
    out = (w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w for w in stems(words))
    return frozenset(w[:-1] if len(w) > 3 and w.endswith("e") else w for w in out)


# "teams" where the profile says "the team" claims more than it holds.
_COUNTED: Final = re.compile(
    r"\b(?:teams|apis|assistants|agents|services|campaigns|stores|reports|guides|apps|pipelines|tools|systems|clients|"
    r"users|projects|products|companies|suites)\b"
)


def unconfirmed_words(text: str, source: str) -> frozenset[str]:
    """Content words of ``text`` that ``source`` never says: an activity, object, outcome or scale of its own."""
    more = set(_COUNTED.findall(text.casefold())) - set(_COUNTED.findall(source.casefold()))
    return _roots(text) - _roots(source) - _roots(_FRAMING) | more


def _canonical(text: str) -> str:
    """One spelling per tool alias and per percentage, so a fact and its rewrite compare equal."""
    for pattern, name in _ALIASES:
        text = pattern.sub(name, text)
    return _PERCENT.sub(r"\1%", _THOUSANDS.sub("", text))


_STOP_WORDS: Final = frozenset(
    "a an and are as at be by for from in into is it its of on or our that the their them they this to was were "
    "with i my me we you your used using use across over per".split()
)


def stems(text: str) -> frozenset[str]:
    """Crude word roots of a text's content words, for "says the same thing" comparisons only."""
    out: set[str] = set()
    for word in re.findall(r"[a-z0-9+#%]+", _canonical(text).casefold()):
        if word in _STOP_WORDS:
            continue
        if len(word) > 4:
            word = re.sub(r"(?:ing|ed|es|s)$", "", word)
            if len(word) > 2 and word[-1] == word[-2]:
                word = word[:-1]
        out.add(word[:6])
    return frozenset(out)


_NUMBER_WORDS: Final = "one two three four five six seven eight nine ten eleven twelve".split()
_WORD_YEARS: Final = re.compile(rf"\b({'|'.join(_NUMBER_WORDS)})(\+?[ -]years?\b)", re.IGNORECASE)
# A trailing clause that adds an outcome: ", reducing ...", ", which ...", " to reduce ...". Lists such as
# ", and reporting" do not start with one of these words.
_TAILS: Final = re.compile(
    r",\s*(?:and\s+)?(?:(?:which|that|thereby|thus|further)\b|(?:while\s+)?(?:reduc|cut|improv|enabl|allow|help|"
    r"ensur|giv|turn|provid|deliver|serv|combin|demonstrat|showcas|highlight|reflect|underscor|align|show|support|"
    r"satisfy|match|maintain|driv|boost|increas|streamlin|mak|strengthen|result|lead|contribut|translat|build|"
    r"foster|creat|sav|speed)(?:t|b)?ing\b)[^.!?]*(?=[.!?]?$)"
    r"|(?<=\w)\s+(?:in order )?to (?:reduce|improve|boost|streamline|find|resolve|answer|support|drive|speed up)\b"
    r"[^.!?,]*(?=[.!?]?$)",
    re.IGNORECASE,
)


def trim_unsupported_tail(sentence: str, source: str) -> str:
    """Cut a trailing outcome clause that ``source`` does not state; a supported one stays."""
    match = _TAILS.search(sentence)
    if match is None:
        return sentence
    said = stems(match.group())
    if said and 10 * len(said & stems(source)) >= 7 * len(said):
        return sentence
    end = sentence[-1] if sentence[-1] in ".!?" else ""
    return sentence[: match.start()].rstrip(" ,") + end


def _nums(text: str) -> set[str]:
    text = _WORD_YEARS.sub(lambda m: f"{_NUMBER_WORDS.index(m[1].casefold()) + 1}{m[2]}", _canonical(text))
    return {n.rstrip(".,").replace(",", "") for n in _NUMBER.findall(text)}


def _tools_nums(text: str, terms: frozenset[str] = frozenset()) -> tuple[set[str], set[str]]:
    tools = _tech_in(text) | {t for t in _SHORT_SKILLS if has_word(t, text)} | {t for t in terms if has_word(t, text)}
    return tools, _nums(text)


# Distinguish creating a deliverable from integrating or consuming someone else's.
# Compare short direct objects, not a fixed vocabulary of products or technologies.
_ACTION_OBJECT = re.compile(
    r"\b(?P<create>built|created|developed|designed|authored|constructed|implemented|architected)\b"
    r"|\b(?P<use>integrated|consumed|called|used|connected to|interfaced with|maintained|supported)\b",
    re.I,
)
_OBJECT_END = re.compile(
    r"\b(?:in|at|by|for|on|from|with|through|using|used|that|which|to|and|or|into|via|as|across|serving)\b"
    r"|[.,;:!?\n]", re.I,
)


def _action_objects(text: str) -> tuple[set[str], set[str]]:
    created: set[str] = set()
    used: set[str] = set()
    for action in _ACTION_OBJECT.finditer(text):
        words = _OBJECT_END.split(text[action.end() : action.end() + 100], 1)[0].split()
        if words:
            (created if action["create"] else used).add(words[-1].casefold().removesuffix("s"))
    return created, used


def _overstates_ownership(text: str, evidence: str) -> bool:
    claimed, _ = _action_objects(text)
    if not claimed:
        return False
    created, used = _action_objects(evidence)
    return bool(claimed & (used - created))


def bullet_supported(bullet: FactBullet, fact: BriefFact | None, position_ok: bool, grounding: Grounding) -> bool:
    """A bullet must cite a fact of its own position and add no tool (alias kin allowed) or number."""
    text = writer_prose(bullet.text)
    if fact is None or not position_ok or has_placeholder(bullet.text) or _overstates_ownership(text, fact.text):
        return False
    f_tools, f_nums = _tools_nums(fact.text, grounding.terms)
    b_tools, b_nums = _tools_nums(_mask(text, grounding.exempt), grounding.terms)
    fact_kin = {
        v.casefold() for key, values in grounding.kin.items() if has_word(key, fact.text) for v in (key, *values)
    }
    allowed = {t.casefold() for t in f_tools} | fact_kin
    folded = {t.casefold() for t in b_tools}
    added = unconfirmed_words(_mask(text, grounding.exempt), " ".join((fact.text, *fact_kin)))
    return folded <= allowed and b_nums <= f_nums and not added


def _bullets_by_label(
    parts: ResumeParts, brief: ModelBrief | None
) -> dict[str, list[tuple[FactBullet, BriefFact | None]]]:
    """Each bullet grouped under its P-label: the normalised position id first, else the owner of its fact."""
    facts = {f.fact_id: f for f in brief.items} if brief else {}
    groups: dict[str, list[tuple[FactBullet, BriefFact | None]]] = {}
    for position in parts.positions:
        label = normalize_position_id(position.position_id, brief) if brief else None
        for bullet in position.bullets:
            fact = facts.get(bullet.fact_id)
            key = label or (fact.position_id if fact and fact.position_id else None)
            if key is not None:
                groups.setdefault(key, []).append((bullet, fact))
    return groups


def count_dropped_bullets(
    parts: ResumeParts, brief: ModelBrief | None, evidence: TailoringFacts, grounding: Grounding
) -> int:
    """Bullets failing ``bullet_supported``, counted before any position fallback."""
    groups = _bullets_by_label(parts, brief)
    count = 0
    for i in range(len(evidence.positions)):
        label = position_label(i)
        for bullet, fact in groups.get(label, ()):
            ok = fact is not None and fact.position_id == label
            count += not bullet_supported(bullet, fact, ok, grounding)
    return count


def profile_text(candidate: Candidate) -> str:
    """All confirmed profile text (selected or not) a claim may be checked against."""
    out: list[str] = [candidate.professional_summary or ""]
    out += [link.url for link in candidate.links]
    for job in candidate.employment:
        out.append(job.company)
        for position in job.positions:
            out += [position.title, *position.highlights]
    out += [skill.name for skill in candidate.skills]
    for project in candidate.projects:
        out += [project.name, project.description or "", *project.highlights, project.tech_stack or ""]
        out += [link.url for link in project.links]
    for cred in candidate.credentials:
        label = date_label(cred.date or "", False)
        out += [cred.name, cred.issuer or "", label, cred.description or ""]
    for edu in candidate.education:
        out += [edu.institution, edu.program or "", edu.credential or "", edu.location or "", *edu.coursework]
    return "\n".join(x for x in out if x)


def covers(text: str, fact: str) -> bool:
    """``text`` already says at least half of what ``fact`` says."""
    wanted = stems(fact)
    return bool(wanted) and 2 * len(wanted & stems(text)) >= len(wanted)


def _checked_bullets(
    bullets: Iterable[tuple[FactBullet, BriefFact | None]], label: str, grounding: Grounding
) -> tuple[list[FactBullet], list[str], list[str]]:
    """The writer's bullets for one position: kept bullets, the fact texts they use and a reason per rejection."""
    kept: list[FactBullet] = []
    used: list[str] = []
    reasons: list[str] = []
    for bullet, fact in bullets:
        own = fact if fact is not None and fact.position_id == label else None
        if own is not None and own.text in used:
            continue
        if own is not None:
            bullet = bullet.model_copy(update={"text": trim_unsupported_tail(bullet.text.strip(), own.text)})
        if bullet_supported(bullet, own, own is not None, grounding):
            kept.append(bullet)
        else:
            reasons.append("bullet_dropped")
            if own is None:
                continue
            kept.append(FactBullet(fact_id=own.fact_id, text=own.text))
        if own is not None:
            used.append(own.text)
    return kept, used, reasons


def _fill_bullets(
    kept: list[FactBullet], used: Sequence[str], highlights: Sequence[str], facts: Sequence[BriefFact], label: str
) -> None:
    """Add confirmed highlights nothing kept says yet, up to ``MAX_HIGHLIGHTS``."""
    for highlight in highlights:
        if len(kept) >= MAX_HIGHLIGHTS:
            break
        if highlight in used or any(covers(b.text, highlight) for b in kept):
            continue
        match = next((f.fact_id for f in facts if f.position_id == label and f.text == highlight), "")
        kept.append(FactBullet(fact_id=match, text=highlight))


def ground_bullets(
    parts: ResumeParts, brief: ModelBrief | None, evidence: TailoringFacts, grounding: Grounding
) -> tuple[ResumeParts, tuple[str, ...]]:
    """One bullet per fact of its own position. A rewrite that adds a tool or number, or drifts off its fact, is
    replaced by the confirmed fact itself, and unused facts fill the role up to ``MAX_HIGHLIGHTS``."""
    facts = tuple({f.fact_id: f for f in brief.items}.values()) if brief else ()
    groups = _bullets_by_label(parts, brief)
    reasons: list[str] = []
    if {"unsupported_number", "unsupported_tech"}.intersection(_claim_flags(writer_prose(parts.summary), grounding)):
        reasons.append("unsupported_summary")
    out: list[PositionBullets] = []
    for i, position in enumerate(evidence.positions):
        label = position_label(i)
        kept, used, rejected = _checked_bullets(groups.get(label, ()), label, grounding)
        reasons += rejected
        fallback = not kept
        _fill_bullets(kept, used, position.highlights, facts, label)
        if fallback and kept:
            reasons.append("position_fallback")
        out.append(PositionBullets(position_id=position.position_id, bullets=tuple(kept)))
    return parts.model_copy(update={"positions": tuple(out)}), tuple(reasons)


def context_block(today: date, creds: tuple[CredentialStatus, ...], *, cap: int = 200) -> str:
    """Date and one line per credential, whole trailing lines dropped to fit. No candidate location."""
    head = [f"Date: {today.isoformat()}"]
    items = [
        f"- {c.name}: expected, ends {c.end or 'unknown'}" if c.expected
        else f"- {c.name}: completed, ended {c.end or 'unknown'}"
        for c in creds
    ]  # fmt: skip
    while items and len("\n".join([*head, *items])) > cap:
        items.pop()
    return "\n".join([*head, *items])


def _mask(text: str, exempt: tuple[str, ...]) -> str:
    for item in exempt:
        if item.strip():
            text = re.sub(re.escape(item), " ", text, flags=re.IGNORECASE)
    return text


def has_word(term: str, text: str) -> bool:
    """``text`` names ``term`` as a whole word, under any of its spellings."""
    term, text = _canonical(term), _canonical(text)
    if term.casefold() == "go":
        return _GO.search(text) is not None
    return re.search(rf"(?<![\w+#.]){re.escape(term.casefold())}(?![\w+#]|\.\w)", text.casefold()) is not None


def _tech_in(text: str) -> set[str]:
    return {t for t in _TECH if has_word(t, text)}


def tools_in(text: str, terms: Iterable[str] = ()) -> frozenset[str]:
    """Known tool names (vocabulary, short skills, given terms) a text mentions."""
    return frozenset(_tools_nums(text, frozenset(terms))[0])


def _claim_flags(text: str, grounding: Grounding) -> tuple[str, ...]:
    """Numbers, tools and finished-credential claims that the confirmed facts do not carry, and placeholders."""
    flags: list[str] = ["placeholder_in_output"] if has_placeholder(text) else []
    text = _mask(text, grounding.exempt)
    if not _nums(text) <= _nums(grounding.allowed):
        flags.append("unsupported_number")
    if (_tech_in(text) - _tech_in(grounding.allowed)) or any(
        has_word(t, text) and not has_word(t, grounding.allowed) for t in grounding.terms
    ):
        flags.append("unsupported_tech")
    if completion_claims(text, grounding.expected):
        flags.append("status_mismatch")
    return tuple(flags)


EXPECTED_MARKERS: Final[tuple[str, ...]] = (
    "expected", "anticipated", "in progress", "pursuing", "currently", "candidate",
)  # fmt: skip
_GENERIC_OBJECTS: Final[frozenset[str]] = frozenset(
    {"coursework", "course", "courses", "project", "projects", "certification", "certifications", "training"}
)
_ABBREV = re.compile(r"\b([A-Za-z]{1,2})\.(?=[A-Za-z]{1,3}\b)")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z])|\n+")


def completion_claims(text: str, creds: Sequence[CredentialStatus]) -> list[tuple[str, str]]:
    """(credential name, sentence hash) for sentences that claim an expected credential as finished."""
    out: list[tuple[str, str]] = []
    pending = [c for c in creds if c.expected]
    if not pending:
        return out
    # "B.Sc." / "Ph.D." must not end a sentence: drop the dots inside such abbreviations.
    flat = _ABBREV.sub(r"\1", text)
    for sentence in _SENTENCE_END.split(flat):
        if not sentence.strip() or any(has_word(m, sentence) for m in EXPECTED_MARKERS):
            continue
        words = re.findall(r"[\w'+#]+", sentence.casefold())
        for i, word in enumerate(words):
            if word not in _DONE or _GENERIC_OBJECTS & set(words[i + 1 : i + 3]):
                continue
            hit = next((c for c in pending if _names_credential(c.name, sentence)), None)
            if hit is not None:
                digest = hashlib.sha256(sentence.strip().encode()).hexdigest()[:12]
                out.append((hit.name, digest))
                break
    return out


def _names_credential(name: str, sentence: str) -> bool:
    folded = _ABBREV.sub(r"\1", name).casefold()
    return folded in sentence.casefold() or any(has_word(w, folded) and has_word(w, sentence) for w in _DEGREE)


# Function and team names a posting uses ("partner with Security, IT, and Engineering"): never employers.
_TEAM_WORDS: Final[frozenset[str]] = frozenset(
    "security it engineering product design finance legal operations ops sales marketing data science platform "
    "infrastructure people hr support compliance risk analytics research leadership management team teams "
    "stakeholders partners customers devops sre qa customer success machine learning trust safety r&d".split()
)


def _team_name(captured: str) -> bool:
    """Every word up to the sentence end is a team word (the capture can run on into the next sentence)."""
    words: list[str] = []
    for raw in captured.split():
        words.append(raw.rstrip(".,-").casefold())
        if raw.endswith("."):
            break
    return bool(words) and all(w in _TEAM_WORDS for w in words)


def _known_org(captured: str, known: str) -> bool:
    """A capitalised run after at/for/with/from may trail into the next word ("Harbor Tools I"): accept any prefix."""
    words = captured.split()
    return any(" ".join(words[:n]).rstrip(".,-").casefold() in known for n in range(len(words), 0, -1))


GAP_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"\b(?:experience|background)\b[^.!?\n]{0,60}\bprimarily\b[^.!?\n]{0,80}\brather than\b", re.I),
    re.compile(r"\blimited (?:professional |hands-on |direct )?experience\b", re.I),
    re.compile(r"\bnot (?:yet )?had the (?:chance|opportunity)\b", re.I),
    re.compile(r"\b(?:although|while) my background\b", re.I),
    re.compile(r"\balthough my (?:formal )?education\b", re.I),
)
# Work-arrangement phrasing only (S40-D7): a work/role/office word near a work mode, or a mode near a work word.
_COMMUTE_CLAIM = re.compile(
    r"\b(?:work|working|role|based|office|position|arrangement)\b[^.!?\n]{0,30}?\b(hybrid|remote(?:ly)?|on-?site|relocation)\b"
    r"|\b(hybrid|remote(?:ly)?|on-?site)\b[^.!?\n]{0,20}?\b(?:work|role|office|arrangement|schedule|basis)\b",
    re.I,
)
_WORK_MODE_IN_POSTING: Final[Mapping[str, re.Pattern[str]]] = {
    "hybrid": re.compile(r"\bhybrid\b", re.I),
    "remote": re.compile(r"\bremote(?:ly)?\b", re.I),
    "on-site": re.compile(r"\bon-?site\b", re.I),
    "relocation": re.compile(r"\brelocat\w*\b", re.I),
}
_RELATIVE_MONTH = re.compile(
    r"\bthis (january|february|march|april|may|june|july|august|september|october|november|december)\b", re.I
)


def _commute_flags(text: str, grounding: Grounding) -> tuple[str, ...]:
    """A remote, hybrid, on-site or relocation claim the posting text does not state."""
    for m in _COMMUTE_CLAIM.finditer(text):
        word = (m.group(1) or m.group(2)).casefold()
        mode = "remote" if word.startswith("remote") else "on-site" if "site" in word else word
        if not _WORK_MODE_IN_POSTING[mode].search(grounding.posting):
            return ("commute_unconfirmed",)
    return ()


def _relative_month_flags(text: str, letter_date: date) -> tuple[str, ...]:
    """"this June" written in a later month of the same year refers to a past month, not the one written."""
    for m in _RELATIVE_MONTH.finditer(text):
        if _MONTH_NUM[m.group(1)[:3].casefold()] < letter_date.month:
            return ("relative_month",)
    return ()
_MONTH_NUM = {name.casefold(): i for i, name in enumerate(_MONTHS, 1)}
_DATE_CLAIM = re.compile(
    r"\b(until|through|to|since|from|ending in)\s+(?:([A-Za-z]{3,9})\.?\s+)?(\d{4})\b",
    re.I,
)


def grounding_entities(
    candidate: Candidate,
) -> tuple[frozenset[str], tuple[DatedEntity, ...], tuple[ProjectFact, ...]]:
    """Employers, dated positions/programs and project texts that attribution and date checks compare against."""
    employers = frozenset(job.company for job in candidate.employment)
    positions: list[DatedEntity] = []
    for job in candidate.employment:
        for position in job.positions:
            coop = employment_tag(position.employment_type) == "Co-op" or _title_carries_tag(position.title, "Co-op")
            positions.append(
                DatedEntity(
                    position.title,
                    job.company,
                    ("co-op",) if coop else (),
                    _month(position.start_date),
                    _month(position.end_date),
                )
            )
    for edu in candidate.education:
        name = edu.program or edu.credential or edu.institution
        positions.append(DatedEntity(name, edu.institution, (), _month(edu.start_date), _month(edu.end_date)))
    projects = tuple(
        ProjectFact(p.name, "\n".join(x for x in (p.description or "", *p.highlights, p.tech_stack or "") if x))
        for p in candidate.projects
    )
    return employers, tuple(positions), projects


_PARAGRAPH_SPLIT: Final = re.compile(r"\n\s*\n")
_SENTENCE_SPLIT: Final = re.compile(r"(?<=[.!?])\s+")


def _sentences(text: str) -> list[str]:
    """Paragraphs first, then sentence ends inside each paragraph."""
    return [s for para in _PARAGRAPH_SPLIT.split(text) for s in _SENTENCE_SPLIT.split(para.strip()) if s]


def _project_attribution(sentences: Iterable[str], grounding: Grounding) -> bool:
    """A sentence naming a project with an employer (or its stored position title) the project's text does not name."""
    orgs = [(e, e) for e in grounding.employers] + [
        (p.name, p.org) for p in grounding.positions if p.org in grounding.employers
    ]
    for sentence in sentences:
        for project in grounding.projects:
            if not has_word(project.name, sentence):
                continue
            for named, org in orgs:
                if has_word(named, sentence) and not has_word(org, project.text):
                    return True
    return False


def _outside(entity: DatedEntity, month_name: str, year: int) -> bool:
    """The claimed month (or bare year) lies outside [start, end]; None = open side."""
    if not month_name:
        return bool((entity.start and year < entity.start.year) or (entity.end and year > entity.end.year))
    month = _MONTH_NUM.get(month_name[:3].casefold())
    if month is None:
        return False
    claim = date(year, month, 1)
    return bool((entity.start and claim < entity.start) or (entity.end and claim > entity.end))


def _named_entities(sentence: str, grounding: Grounding) -> list[DatedEntity]:
    return [
        e
        for e in grounding.positions
        if has_word(e.name, sentence) or has_word(e.org, sentence) or any(has_word(a, sentence) for a in e.aliases)
    ]


def _date_mismatch(sentences: Iterable[str], grounding: Grounding) -> bool:
    """A claimed month/year outside the dates of the one entity a sentence names."""
    for sentence in sentences:
        hit = _named_entities(sentence, grounding)
        if len(hit) != 1:  # none or ambiguous (an alias shared by two entities hits both): no flag
            continue
        for _word, month_name, year in _DATE_CLAIM.findall(sentence):
            if _outside(hit[0], month_name, int(year)):
                return True
    return False


def cross_check(letter: str, resume: str) -> tuple[str, ...]:
    """Soft flag: a tech term the letter names that the final résumé text lacks."""
    return ("letter_resume_mismatch",) if _tech_in(letter) - _tech_in(resume) else ()


def _letter_form_flags(text: str, grounding: Grounding) -> list[str]:
    """Length, work arrangement, timing and paragraph shape."""
    flags: list[str] = []
    if not LETTER_WORDS[0] <= len(text.split()) <= LETTER_WORDS[1]:
        flags.append("letter_length")
    flags.extend(_commute_flags(text, grounding))
    if grounding.today is not None:
        flags.extend(_relative_month_flags(text, grounding.today))
    paras = [p for p in _PARAGRAPH_SPLIT.split(text) if p.strip()]
    company = grounding.company.casefold()
    if len(paras) != 4 or (company and not (company in paras[0].casefold() and company in paras[-1].casefold())):
        flags.append("letter_shape")
    return flags


def _letter_claim_flags(text: str, grounding: Grounding) -> list[str]:
    """Letter-only hard rules over its sentences (PD3)."""
    sentences = _sentences(text)
    flags: list[str] = []
    if grounding.projects and _project_attribution(sentences, grounding):
        flags.append("project_attribution")
    if any(p.search(s) for s in sentences for p in GAP_PATTERNS):
        flags.append("gap_admission")
    if grounding.positions and _date_mismatch(sentences, grounding):
        flags.append("date_mismatch")
    return flags


def check(text: str, *, kind: str, grounding: Grounding) -> tuple[str, ...]:
    """Deterministic flags on the text as given.

    A10-R30 gate: the flags in HARD_FLAGS get one targeted revision and park before the form if they survive;
    every other flag is soft.
    """
    flags = list(_claim_flags(text, grounding))
    masked = _mask(text, grounding.exempt)
    if _overstates_ownership(masked, grounding.allowed):
        flags.append("ownership_mismatch")
    known = grounding.allowed.casefold()
    if any(not _known_org(org, known) and not _team_name(org) for org in _ORG.findall(masked)):
        flags.append("unsupported_employer")
    if kind == "resume" and len([line for line in text.splitlines() if line.strip()]) > MAX_RESUME_LINES:
        flags.append("resume_over_one_page")
    if kind == "letter":
        flags.extend(_letter_form_flags(text, grounding))
    if any(phrase in text.casefold() for phrase in _CLICHES):
        flags.append("banned_phrase")
    if kind == "letter":
        flags.extend(_letter_claim_flags(text, grounding))
    return tuple(flags)


def sentence_flags(sentence: str, grounding: Grounding) -> tuple[tuple[str, ...], bool]:
    """(claim flags, whether any gate rule rejects this one sentence)."""
    claims = _claim_flags(sentence, grounding)
    rejected = set(check(sentence, kind="letter", grounding=grounding)) - {"letter_length", "letter_shape"}
    return claims, bool(claims or rejected)
