"""Pure deterministic posting identity and search policies."""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Protocol
from urllib.parse import parse_qsl, urlencode, urlsplit

from job_automation.jobs.domain.models import (
    Eligibility,
    Job,
    JobChunks,
    JobFingerprint,
    JobLocation,
    JobModel,
    JobPostingFacts,
    JobRequirements,
    JobSourceKey,
    MatchResult,
    ProviderPosting,
    Route,
    Score,
    SearchScope,
    SearchTarget,
    WorkAuthorizationAssumption,
)
from job_automation.shared.ids import stable_id


def normalize_label(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


_CANADA = (
    ("AB", "Alberta"),
    ("BC", "British Columbia"),
    ("MB", "Manitoba"),
    ("NB", "New Brunswick"),
    ("NL", "Newfoundland and Labrador"),
    ("NS", "Nova Scotia"),
    ("NT", "Northwest Territories"),
    ("NU", "Nunavut"),
    ("ON", "Ontario"),
    ("PE", "Prince Edward Island"),
    ("QC", "Quebec"),
    ("SK", "Saskatchewan"),
    ("YT", "Yukon"),
)

_UNITED_STATES = (
    ("AL", "Alabama"),
    ("AK", "Alaska"),
    ("AZ", "Arizona"),
    ("AR", "Arkansas"),
    ("CA", "California"),
    ("CO", "Colorado"),
    ("CT", "Connecticut"),
    ("DE", "Delaware"),
    ("DC", "District of Columbia"),
    ("FL", "Florida"),
    ("GA", "Georgia"),
    ("HI", "Hawaii"),
    ("ID", "Idaho"),
    ("IL", "Illinois"),
    ("IN", "Indiana"),
    ("IA", "Iowa"),
    ("KS", "Kansas"),
    ("KY", "Kentucky"),
    ("LA", "Louisiana"),
    ("ME", "Maine"),
    ("MD", "Maryland"),
    ("MA", "Massachusetts"),
    ("MI", "Michigan"),
    ("MN", "Minnesota"),
    ("MS", "Mississippi"),
    ("MO", "Missouri"),
    ("MT", "Montana"),
    ("NE", "Nebraska"),
    ("NV", "Nevada"),
    ("NH", "New Hampshire"),
    ("NJ", "New Jersey"),
    ("NM", "New Mexico"),
    ("NY", "New York"),
    ("NC", "North Carolina"),
    ("ND", "North Dakota"),
    ("OH", "Ohio"),
    ("OK", "Oklahoma"),
    ("OR", "Oregon"),
    ("PA", "Pennsylvania"),
    ("RI", "Rhode Island"),
    ("SC", "South Carolina"),
    ("SD", "South Dakota"),
    ("TN", "Tennessee"),
    ("TX", "Texas"),
    ("UT", "Utah"),
    ("VT", "Vermont"),
    ("VA", "Virginia"),
    ("WA", "Washington"),
    ("WV", "West Virginia"),
    ("WI", "Wisconsin"),
    ("WY", "Wyoming"),
)


def _region_key(value: str) -> str:
    folded = unicodedata.normalize("NFKD", value).casefold()
    return "".join(character for character in folded if character.isalnum())


def _region_table(pairs: tuple[tuple[str, str], ...]) -> dict[str, str]:
    table: dict[str, str] = {}
    for code, name in pairs:
        table[_region_key(code)] = code
        table[_region_key(name)] = code
    return table


_REGIONS = {"CA": _region_table(_CANADA), "US": _region_table(_UNITED_STATES)}


def region_code(country_code: str, region: str) -> str | None:
    """Return the ISO 3166-2 subdivision code for a known code or name."""
    table = _REGIONS.get(country_code.upper())
    return table.get(_region_key(region)) if table is not None else None


def region_matches(country_code: str, left: str | None, right: str | None) -> bool:
    """Compare two region labels, accepting a known code and name pair."""
    if not left or not right:
        return False
    left_code = region_code(country_code, left)
    right_code = region_code(country_code, right)
    if left_code is not None and right_code is not None:
        return left_code == right_code
    return _region_key(left) == _region_key(right)


@dataclass(frozen=True, slots=True)
class TitleFamily:
    """A finite, verified title vocabulary with explicit relation groups."""

    canonical: str
    aliases: tuple[str, ...]
    adjacent: tuple[str, ...]
    related: tuple[str, ...]

    @property
    def members(self) -> tuple[str, ...]:
        return (self.canonical, *self.aliases, *self.adjacent, *self.related)


_TITLE_FAMILIES = (
    TitleFamily(
        canonical="Software Developer",
        aliases=("Software Engineer", "Programmer", "Application Developer"),
        adjacent=("Backend Developer", "Frontend Developer", "Full Stack Developer", "Web Developer"),
        related=("Mobile Developer", "Game Developer", "Embedded Developer"),
    ),
    TitleFamily(
        canonical="Data Analyst",
        aliases=("Data Analytics Analyst", "Business Intelligence Analyst"),
        adjacent=("Analytics Engineer", "Reporting Analyst"),
        related=("Data Scientist", "Data Engineer"),
    ),
    TitleFamily(
        canonical="Data Scientist",
        aliases=("Applied Scientist", "Data Science Engineer"),
        adjacent=("Machine Learning Engineer", "ML Engineer"),
        related=("Data Analyst", "Research Scientist"),
    ),
    TitleFamily(
        canonical="DevOps Engineer",
        aliases=("Site Reliability Engineer", "Platform Engineer"),
        adjacent=("Infrastructure Engineer", "Cloud Engineer"),
        related=("Security Engineer", "Network Engineer"),
    ),
    TitleFamily(
        canonical="QA Engineer",
        aliases=("Quality Assurance Engineer", "Software Tester"),
        adjacent=("Test Engineer", "Automation Engineer"),
        related=("QA Analyst", "Release Engineer"),
    ),
    TitleFamily(
        canonical="Product Manager",
        aliases=("Product Owner", "Technical Product Manager"),
        adjacent=("Program Manager", "Project Manager"),
        related=("Business Analyst", "Product Analyst"),
    ),
)


@dataclass(frozen=True, slots=True)
class TitleOption:
    """One admissible same-family title a model may select for a pass."""

    option_id: str
    base_target: SearchTarget
    proposed_target: SearchTarget
    relation: str


def title_family(title: str) -> TitleFamily | None:
    """Resolve by canonical title, then alias, adjacent and related membership."""
    normalized = normalize_label(title)
    for relation in ("canonical", "aliases", "adjacent", "related"):
        for family in _TITLE_FAMILIES:
            members = (family.canonical,) if relation == "canonical" else getattr(family, relation)
            if normalized in {normalize_label(member) for member in members}:
                return family
    return None


def expansion_options(
    target: SearchTarget, issued_titles: frozenset[str], pass_number: int
) -> tuple[TitleOption, ...]:
    """Offer only verified same-family titles that would produce a new lookup."""
    family = title_family(target.title)
    if family is None or pass_number not in (1, 2):
        return ()
    grouped: tuple[tuple[str, tuple[str, ...]], ...] = (
        (("alias", family.aliases), ("adjacent", family.adjacent))
        if pass_number == 1
        else (("related", family.related),)
    )
    options: list[TitleOption] = []
    for relation, titles in grouped:
        for title in titles:
            normalized = normalize_label(title)
            if normalized in issued_titles or normalized == normalize_label(target.title):
                continue
            proposed = SearchTarget(title=title, seniority=target.seniority)
            if not expansion_allowed(target, proposed):
                continue
            options.append(
                TitleOption(
                    option_id=stable_id(
                        "title-option",
                        normalize_label(target.title),
                        str(target.seniority),
                        normalized,
                        str(proposed.seniority),
                    ),
                    base_target=target,
                    proposed_target=proposed,
                    relation=relation,
                )
            )
    return tuple(options)


_LEVEL_WORDS = {
    "entry_junior": ("entry", "junior", "jr"),
    "intermediate": ("intermediate", "mid"),
    "senior": ("senior", "sr"),
    "staff_lead": ("staff", "lead"),
    "principal": ("principal",),
}
_LEVELS = tuple(_LEVEL_WORDS)


def expansion_allowed(original: SearchTarget, proposed: SearchTarget) -> bool:
    """Reject unknown or more-than-adjacent seniority changes."""
    if original.seniority is None:
        return proposed.seniority is None
    if proposed.seniority is None:
        return False
    return abs(_LEVELS.index(original.seniority) - _LEVELS.index(proposed.seniority)) <= 1


def fingerprint(facts: JobPostingFacts) -> JobFingerprint | None:
    location = facts.location
    if not location or not location.country_code or not location.region or not location.city:
        return None
    return JobFingerprint(
        company=normalize_label(facts.company),
        title=normalize_label(facts.title),
        location=JobLocation(
            country_code=location.country_code,
            region=normalize_label(location.region),
            city=normalize_label(location.city),
        ),
    )


_TRACKING_PARAMS = frozenset({"gclid", "fbclid", "ref", "source", "src", "mc_cid", "mc_eid", "trk"})


def apply_key(apply_url: str | None, company: str, requisition_id: str | None) -> str | None:
    """Employer-side identity: URL minus tracking, else company plus requisition."""
    if apply_url:
        parts = urlsplit(apply_url)
        query = sorted(
            (k.casefold(), v)
            for k, v in parse_qsl(parts.query)
            if not k.casefold().startswith("utm_") and k.casefold() not in _TRACKING_PARAMS
        )
        return f"{(parts.hostname or '').casefold()}{parts.path.rstrip('/')}?{urlencode(query)}"
    if requisition_id:
        return f"{normalize_label(company)}#{requisition_id.strip().casefold()}"
    return None


def identity_fingerprint(posting: ProviderPosting) -> JobFingerprint | None:
    """Stored identity: the employer apply key when known, else the facts fingerprint."""
    key = apply_key(posting.apply_url, posting.facts.company, posting.requisition_id)
    if key is None:
        return fingerprint(posting.facts)
    return JobFingerprint(company=key, title="apply-key", location=JobLocation(city="apply-key"))


def title_level(title: str) -> str | None:
    """Return the single stated seniority level of a title, if unambiguous."""
    normalized = normalize_label(title)
    levels = {
        level
        for level, words in _LEVEL_WORDS.items()
        if any(re.search(r"(?<!\w)" + word + r"(?!\w)", normalized) for word in words)
    }
    return next(iter(levels)) if len(levels) == 1 else None


def matches_scope(
    facts: JobPostingFacts,
    target: SearchTarget,
    scope: SearchScope,
    *,
    today: date,
    maximum_posting_age_days: int | None,
    excluded_companies: tuple[str, ...],
) -> bool:
    title = normalize_label(facts.title)
    search_title = normalize_label(target.title)
    if not re.search(r"(?<!\w)" + re.escape(search_title) + r"(?!\w)", title):
        return False
    if target.seniority is not None:
        level = title_level(facts.title)
        if level is not None and level != target.seniority:
            return False
    if scope.work_mode == "hybrid":
        if facts.work_mode not in {"hybrid", "onsite"}:
            return False
    elif facts.work_mode != scope.work_mode:
        return False
    if scope.work_mode == "remote":
        if scope.country_code not in facts.remote_country_codes:
            return False
    else:
        loc = facts.location
        if (
            not loc
            or loc.country_code != scope.country_code
            or not loc.region
            or not loc.city
            or not region_matches(scope.country_code, loc.region, scope.region)
            or normalize_label(loc.city) != normalize_label(scope.city or "")
        ):
            return False
    if normalize_label(facts.company) in {normalize_label(c) for c in excluded_companies}:
        return False
    return not (
        maximum_posting_age_days is not None
        and facts.posted_on is not None
        and facts.posted_on < today - timedelta(days=maximum_posting_age_days)
    )


def matches_keywords(
    facts: JobPostingFacts, description: str | None, excluded_keywords: tuple[str, ...]
) -> bool:
    haystack = normalize_label(facts.title + " " + (description or ""))
    return not any(normalize_label(keyword) in haystack for keyword in excluded_keywords)


def eligible(
    facts: JobPostingFacts,
    target: SearchTarget,
    scope: SearchScope,
    *,
    today: date,
    maximum_posting_age_days: int | None,
    excluded_companies: tuple[str, ...],
    excluded_keywords: tuple[str, ...],
    description: str | None,
) -> bool:
    """Structural admission first, then the profile-wide keyword filter."""
    return matches_scope(
        facts,
        target,
        scope,
        today=today,
        maximum_posting_age_days=maximum_posting_age_days,
        excluded_companies=excluded_companies,
    ) and matches_keywords(facts, description, excluded_keywords)


@dataclass(frozen=True, slots=True)
class QueueCandidate:
    job_id: str
    pass_number: int
    query_ordinal: int
    provider_ordinal: int
    source_id: str
    facts: JobPostingFacts


def order_queue(candidates: tuple[QueueCandidate, ...]) -> tuple[QueueCandidate, ...]:
    ordered = sorted(candidates, key=lambda c: (c.pass_number, c.query_ordinal, c.provider_ordinal, c.source_id))
    output: list[QueueCandidate] = []
    for pass_number in sorted({item.pass_number for item in ordered}):
        items = [item for item in ordered if item.pass_number == pass_number]
        known: list[QueueCandidate] = []
        unknown: list[QueueCandidate] = []
        for item in items:
            compensation = item.facts.compensation
            (known if compensation and compensation.minimum is not None else unknown).append(item)
        groups: dict[tuple[str, str], list[QueueCandidate]] = defaultdict(list)
        for item in known:
            pay = item.facts.compensation
            assert pay is not None
            groups[(pay.currency, pay.period)].append(item)
        for group in groups.values():
            group.sort(
                key=lambda item: (
                    item.facts.compensation.minimum
                    if item.facts.compensation and item.facts.compensation.minimum is not None
                    else Decimal(0)
                ),
                reverse=True,
            )
        indexes: dict[tuple[str, str], int] = defaultdict(int)
        for item in known:
            pay = item.facts.compensation
            assert pay is not None
            key = (pay.currency, pay.period)
            output.append(groups[key][indexes[key]])
            indexes[key] += 1
        output.extend(unknown)
    return tuple(output)


@dataclass(frozen=True, slots=True)
class IdentityGroup:
    """Resolved observations; held groups must never reach extraction."""

    postings: tuple[ProviderPosting, ...]
    job_id: str | None
    terminal: bool
    held: bool
    canonical_source: JobSourceKey | None = None


def _canonical(postings: list[ProviderPosting], owner: Job | None = None) -> JobSourceKey:
    sources = {posting.alias.source for posting in postings}
    if owner is not None:
        sources.update(alias.source for alias in owner.aliases)
    indeed = sorted((key for key in sources if key.provider == "indeed"), key=lambda key: key.provider_job_id)
    if indeed:
        return indeed[0]
    return owner.canonical_source if owner is not None else postings[0].alias.source


def resolve_identities(postings: tuple[ProviderPosting, ...], stored: tuple[Job, ...]) -> tuple[IdentityGroup, ...]:
    """Resolve exact source keys first, then only unambiguous cross-provider matches."""
    aliases = {alias.source: job for job in stored for alias in job.aliases}
    unique: dict[JobSourceKey, ProviderPosting] = {}
    conflicts: set[JobSourceKey] = set()
    for posting in sorted(
        postings,
        key=lambda p: (p.alias.source.provider, p.alias.source.provider_job_id, p.alias.url, p.facts.model_dump_json()),
    ):
        prior = unique.setdefault(posting.alias.source, posting)
        if prior != posting:
            conflicts.add(posting.alias.source)
    buckets: dict[str, list[ProviderPosting]] = defaultdict(list)
    for posting in unique.values():
        fp = fingerprint(posting.facts)
        key = apply_key(posting.apply_url, posting.facts.company, posting.requisition_id) or (
            fp.model_dump_json() if fp else posting.alias.source.model_dump_json()
        )
        buckets[key].append(posting)
    results: list[IdentityGroup] = []
    for bucket in buckets.values():
        disputed = [posting for posting in bucket if posting.alias.source in conflicts]
        for posting in disputed:
            bucket.remove(posting)
            results.append(IdentityGroup((posting,), None, False, True))
        if not bucket:
            continue
        matched: dict[str, list[ProviderPosting]] = defaultdict(list)
        unowned: list[ProviderPosting] = []
        for posting in bucket:
            owner = aliases.get(posting.alias.source)
            (matched[owner.job_id] if owner else unowned).append(posting)
        bucket_fingerprint = identity_fingerprint(bucket[0])
        if bucket_fingerprint is not None:
            for job in stored:
                if job.fingerprint == bucket_fingerprint or (
                    job.terminal is not None and job.terminal.fingerprint == bucket_fingerprint
                ):
                    matched.setdefault(job.job_id, [])
        owners = {job.job_id: job for job in stored if job.job_id in matched}
        terminal_ids = {job_id for job_id, owner in owners.items() if owner.terminal is not None}
        for job_id, members in sorted(matched.items()):
            owner = owners[job_id]
            # Only one owner and one foreign source can acquire a new alias.
            candidates = [
                p
                for p in unowned
                # An equal employer apply key is the same vacancy even on the same board.
                if (p.apply_url or p.requisition_id)
                or all(a.source.provider != p.alias.source.provider for a in owner.aliases)
            ]
            if len(matched) == 1 and len(candidates) == 1 and len(unowned) == 1 and not (terminal_ids - {job_id}):
                members.append(candidates[0])
                unowned.remove(candidates[0])
            if members:
                results.append(
                    IdentityGroup(tuple(members), job_id, owner.terminal is not None, False, _canonical(members, owner))
                )
        indeed = [p for p in unowned if p.alias.source.provider == "indeed"]
        linkedin = [p for p in unowned if p.alias.source.provider == "linkedin"]
        terminals = [
            j.terminal
            for j in stored
            if j.terminal is not None
            and j.terminal.fingerprint is not None
            and any(identity_fingerprint(p) == j.terminal.fingerprint for p in bucket)
        ]
        terminal_bucket = bool(terminals)
        if len(indeed) == 1 and len(linkedin) == 1 and not matched and not terminal_bucket:
            results.append(IdentityGroup((indeed[0], linkedin[0]), None, False, False, indeed[0].alias.source))
        else:
            for posting in unowned:
                independent_indeed = (
                    posting.alias.source.provider == "indeed"
                    and bool(terminals or owners)
                    and all(
                        terminal.source.provider == "indeed" and terminal.source != posting.alias.source
                        for terminal in terminals
                    )
                )
                ambiguous = (
                    (terminal_bucket and not independent_indeed)
                    or (bool(matched) and not independent_indeed)
                    or (posting.alias.source.provider == "linkedin" and len(indeed) > 1)
                )
                results.append(
                    IdentityGroup((posting,), None, False, ambiguous, None if ambiguous else posting.alias.source)
                )
    # A vacancy can have changed title or locality between observations. Its
    # established source identity remains stronger than the fingerprint bucket.
    merged: list[IdentityGroup] = []
    owned_positions: dict[str, int] = {}
    for group in results:
        if group.job_id is None or group.job_id not in owned_positions:
            if group.job_id is not None:
                owned_positions[group.job_id] = len(merged)
            merged.append(group)
            continue
        index = owned_positions[group.job_id]
        existing_group = merged[index]
        members = list(existing_group.postings + group.postings)
        owner = next(job for job in stored if job.job_id == group.job_id)
        merged[index] = IdentityGroup(
            tuple(members),
            group.job_id,
            existing_group.terminal or group.terminal,
            existing_group.held or group.held,
            _canonical(members, owner),
        )
    return tuple(merged)


@dataclass(frozen=True, slots=True)
class Qualification:
    """One scorable requirement handed to the evidence callback."""

    kind: str
    name: str
    importance: str | None
    minimum_years: Decimal | None = None


def weight(importance: str | None) -> int:
    return 2 if importance == "required" else 1


def score_requirements(reqs: JobRequirements, supported: Callable[[Qualification], bool]) -> Score:
    """Weighted share of distinct qualifications the candidate evidences (unrounded)."""
    units: dict[tuple[str, ...], tuple[int, tuple[Qualification, ...], bool]] = {}

    def add(items: tuple[Qualification, ...], importance: str | None, any_of: bool = False) -> None:
        key = tuple(sorted(f"{q.kind}:{normalize_label(q.name)}" for q in items))
        old = units.get(key)
        units[key] = (max(weight(importance), old[0] if old else 0), items, any_of)

    for group in reqs.professional:
        terms = tuple(Qualification(t.kind, t.name, group.importance, t.minimum_years) for t in group.terms)
        if group.operator == "any_of":
            add(terms, group.importance, True)
        else:
            for term in terms:
                add((term,), group.importance)
    for exp in reqs.experience:
        subject = exp.subject or "general experience"
        add((Qualification(exp.kind, subject, exp.importance, exp.minimum_years),), exp.importance)
    for adm in reqs.administrative:
        if adm.kind in ("degree", "license"):
            add((Qualification(adm.kind, adm.value, adm.importance),), adm.importance)
    earned = possible = 0
    gaps: list[str] = []
    for unit_weight, items, any_of in units.values():
        possible += unit_weight
        if any(supported(q) for q in items) if any_of else supported(items[0]):
            earned += unit_weight
        else:
            gaps.append(" | ".join(q.name for q in items))
    return Score(value=100 * earned / possible if possible else 0.0, gaps=tuple(gaps), possible=possible)


class AuthorizationFact(Protocol):
    """Structural view of a confirmed candidate work-authorization fact."""

    @property
    def country_code(self) -> str: ...
    @property
    def authorized(self) -> bool: ...
    @property
    def requires_sponsorship(self) -> bool | None: ...


def work_eligibility(
    reqs: JobRequirements,
    authorizations: Sequence[AuthorizationFact],
    assumptions: Sequence[WorkAuthorizationAssumption],
) -> Eligibility:
    """Explicit candidate fact first, then the preferences assumption, else unknown."""
    facts = {a.country_code: a for a in authorizations}
    assumed = {a.country_code for a in assumptions if a.assumes_authorized}
    result: Eligibility = "met"
    for adm in reqs.administrative:
        if adm.importance != "required" or adm.kind not in ("work_authorization", "sponsorship"):
            continue
        if not adm.country_code:
            continue
        fact = facts.get(adm.country_code)
        if fact is None:
            ok = True if adm.country_code in assumed else None
        elif adm.kind == "work_authorization":
            ok = fact.authorized
        else:
            ok = None if fact.requires_sponsorship is None else not fact.requires_sponsorship
        if ok is False:
            return "failed"
        if ok is None:
            result = "unknown"
    return result


def match_job(
    model: JobModel,
    evidence: tuple[Callable[[Qualification], bool], Sequence[AuthorizationFact]],
) -> MatchResult:
    """S11 rule: first hard fail (country, clearance, skill years) or coverage below 60% skips; else proceed."""
    supported, authorizations = evidence
    allowed = {fact.country_code.strip().upper() for fact in authorizations if fact.authorized}
    if any(code.strip().upper() not in allowed for code in model.countries):
        visa = model.sponsorship == "not_offered"
        return MatchResult(route="skip", reason="hard_visa" if visa else "hard_country", coverage=0.0)
    posted = {code.strip().upper() for code in model.countries}
    if model.sponsorship == "not_offered" and any(
        fact.authorized and fact.requires_sponsorship is True and fact.country_code.strip().upper() in posted
        for fact in authorizations
    ):
        return MatchResult(route="skip", reason="hard_visa", coverage=0.0)
    if model.clearance_required:
        return MatchResult(route="skip", reason="hard_clearance", coverage=0.0)
    unchecked: tuple[str, ...] = ("min_years",) if model.min_years is not None else ()
    held = 0
    for skill in model.required_skills:
        bare = supported(Qualification("skill", skill.name, "required"))
        if skill.min_years is None:
            unchecked += (skill.name,)
        elif bare and not supported(Qualification("skill", skill.name, "required", Decimal(str(skill.min_years)))):
            return MatchResult(route="skip", reason="hard_years", coverage=0.0, unchecked=unchecked)
        held += bare
    coverage = held / len(model.required_skills) if model.required_skills else 1.0
    if coverage < 0.6:
        return MatchResult(route="skip", reason="skills_below_60", coverage=coverage, unchecked=unchecked)
    return MatchResult(route="proceed", coverage=coverage, unchecked=unchecked)


def route(score: float, eligibility: Eligibility) -> Route:
    if eligibility == "failed" or score < 50:
        return "drop"
    if score < 60:
        return "close"
    return "park" if eligibility == "unknown" else "advance"


_TOKEN = re.compile(r"[a-z0-9+#.]+")


def _tokens(value: str) -> tuple[str, ...]:
    """Tokenize words while dropping sentence-final dots but keeping .NET.

    A quote that ends in a period must validate the same as the same quote
    without one: an exact evidence excerpt is often a complete sentence.
    """
    tokens: list[str] = []
    for raw in _TOKEN.findall(value.casefold()):
        token = raw.strip(".")
        if not token:
            continue
        if raw.startswith(".") and raw[1:2].isalnum():
            token = "." + token
        tokens.append(token)
    return tuple(tokens)


def supports_name(quote: str, name: str) -> bool:
    required = _tokens(name)
    quoted = set(_tokens(quote))
    return bool(required) and all(token in quoted for token in required)


EVIDENCE_CHUNKS = ("requirements", "skills", "unlabeled", "responsibilities")


def naming(name: str) -> Callable[[str], bool]:
    return lambda line: supports_name(line, name)


def shortest(lines: Sequence[str], match: Callable[[str], bool]) -> str | None:
    return min((line for line in lines if match(line)), key=len, default=None)


def stating_years(value: float) -> Callable[[str], bool]:
    pattern = re.compile(rf"(?<![\d.]){value:g}\+?\s*(?:years|yrs)", re.IGNORECASE)
    return lambda line: pattern.search(line) is not None


CUES = {
    "countries": re.compile(r"authori[sz]ed to work|work (?:authori[sz]ation|permit)|eligible to work", re.IGNORECASE),
    "sponsorship": re.compile(r"sponsor", re.IGNORECASE),
    "clearance_required": re.compile(r"clearance", re.IGNORECASE),
    "degree": re.compile(r"degree|bachelor|master|ph\.?d", re.IGNORECASE),
}


def cue(field: str) -> Callable[[str], bool]:
    return lambda line: CUES[field].search(line) is not None


def evidence_lines(model: JobModel, chunks: JobChunks) -> JobModel:
    """Add the shortest verbatim chunk line for each skill and the min-years number no requirement line supports."""
    lines = [r.strip() for key in EVIDENCE_CHUNKS for r in getattr(chunks, key).splitlines() if r.strip()]
    wanted = [naming(name) for name in (*(s.name for s in model.required_skills), *model.preferred_skills)]
    if model.min_years is not None:
        wanted.append(stating_years(model.min_years))
    wanted.extend(cue(field) for field in CUES if getattr(model, field))
    found = tuple(model.requirements)
    for match in wanted:
        if shortest(found, match) is None and (line := shortest(lines, match)) is not None:
            found += (line,)
    return model.model_copy(update={"requirements": found})
