"""Pure deterministic posting identity and search policies."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Final, Literal, Protocol
from urllib.parse import parse_qsl, urlencode, urlsplit

import pycountry

from job_automation.jobs.domain.models import (
    DegreeCheck,
    DegreeLevel,
    DegreeStatus,
    GroupMark,
    JobChunks,
    JobEvidence,
    JobFingerprint,
    JobLocation,
    JobModel,
    JobPostingFacts,
    MatchResult,
    ProfessionalGroup,
    ProfessionalTerm,
    ProviderPosting,
    SkipReason,
    YearsCheck,
    YearsReason,
)
from job_automation.skills.domain.mentions import mention_pattern
from job_automation.skills.domain.resolver import plain_skill_name
from job_automation.skills.domain.seed import build_seed_catalog

MATCHER_VERSION: Final[str] = "matcher-v9"  # D18: bump on any match-rule change; differing stamps re-evaluate skips

# Shared by JD section splitting and the deterministic skill prescreen. A conversational
# "look for" phrase only starts a section when it is the entire heading.
REQUIREMENT_HEADING: Final = (
    r"requirement|qualific|must have|nice to have|prefer|who you are|about you"
    r"|what (?:you|we)(?:['’]ll| will)? (?:need|bring)|you(?:['’]ll| will) need"
    r"|^(?:essential|desirable)(?: criteria| skills)?\s*:?$"
    r"|^what\s+we(?:\s+look|(?:\s+are|['’]re)\s+looking)\s+for\s*:?$"
)


def normalize_label(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _subdivisions(country: str, *kinds: str) -> tuple[tuple[str, str], ...]:
    """(code, name) of a country's ISO 3166-2 subdivisions of those kinds, ordered by name."""
    found = (item for item in pycountry.subdivisions if item.country_code == country and item.type in kinds)
    return tuple(sorted(((item.code.partition("-")[2], item.name) for item in found), key=lambda pair: pair[1]))


CA_REGIONS: Final = _subdivisions("CA", "Province", "Territory")
US_REGIONS: Final = _subdivisions("US", "State", "District")


def _region_key(value: str) -> str:
    folded = unicodedata.normalize("NFKD", value).casefold()
    return "".join(character for character in folded if character.isalnum())


def _region_table(pairs: tuple[tuple[str, str], ...]) -> dict[str, str]:
    return {_region_key(label): code for code, name in pairs for label in (code, name)}


_REGIONS = {"CA": _region_table(CA_REGIONS), "US": _region_table(US_REGIONS)}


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


# Greenhouse serves one posting on either host; keys are stored under the newer one.
_HOSTS: Final[Mapping[str, str]] = {
    "boards.greenhouse.io": "job-boards.greenhouse.io",
    "boards.eu.greenhouse.io": "job-boards.eu.greenhouse.io",
}


def apply_key(apply_url: str | None, company: str, requisition_id: str | None) -> str | None:
    """Employer-side identity: URL minus tracking, else company plus requisition."""
    if apply_url:
        parts = urlsplit(apply_url)
        query = sorted(
            (k.casefold(), v)
            for k, v in parse_qsl(parts.query)
            if not k.casefold().startswith("utm_") and k.casefold() not in _TRACKING_PARAMS
        )
        host = (parts.hostname or "").casefold()
        host, path, values = _HOSTS.get(host, host), parts.path.rstrip("/"), dict(query)
        if host.endswith(".greenhouse.io") and path == "/embed/job_app" and {"for", "token"} <= values.keys():
            path, query = f"/{values['for']}/jobs/{values['token']}", []  # the same posting as its job page
        return f"{host}{path}?{urlencode(query)}"
    if requisition_id:
        return f"{normalize_label(company)}#{requisition_id.strip().casefold()}"
    return None


def identity_fingerprint(posting: ProviderPosting) -> JobFingerprint | None:
    """Stored identity: the employer apply key when known, else the facts fingerprint."""
    key = apply_key(posting.apply_url, posting.facts.company, posting.requisition_id)
    if key is None:
        return fingerprint(posting.facts)
    return JobFingerprint(company=key, title="apply-key", location=JobLocation(city="apply-key"))


def former_fingerprints(posting: ProviderPosting) -> tuple[JobFingerprint, ...]:
    """Identities the same posting may have been stored under before hosts were normalised (old host)."""
    current = identity_fingerprint(posting)
    if current is None:
        return ()
    return tuple(
        current.model_copy(update={"company": old + current.company.removeprefix(new)})
        for old, new in _HOSTS.items()
        if current.company.startswith(f"{new}/")
    )


_COMPANY_SUFFIXES: Final = frozenset(
    "ab ag bv co company corp corporation gmbh inc incorporated kk limited llc llp lp ltd nv oy plc pte pty sa sas srl"
    .split()
)
_WORK_MODE: Final = re.compile(r"\b(?:fully[ -])?(?:remote|hybrid|on[ -]?site)\b", re.IGNORECASE)
_BRACKET: Final = re.compile(r"\([^()]*\)|\[[^\[\]]*\]")
_SKETCH_SIZE: Final = 256
_SHINGLE: Final = 3
_SAME_TEXT: Final = 0.8  # share of three-word runs two descriptions of one job have in common


@dataclass(frozen=True, slots=True)
class PostingPrint:
    """What a person would recognise a job by, small enough to keep: a repost gets a new board id but keeps these.

    The description is kept only as a sketch: the smallest hashes of its three-word runs.
    """

    company: str
    title: str
    location: str
    sketch: tuple[int, ...]


def place_of(facts: JobPostingFacts) -> str:
    """The posting's stated place in one line; remote countries when it names none."""
    at = facts.location
    parts = [p for p in (at.city, at.region, at.country_code) if p] if at is not None else []
    return ", ".join(parts) or ", ".join(facts.remote_country_codes)


def _sketch(text: str) -> tuple[int, ...]:
    words = re.findall(r"\w+", _WORK_MODE.sub(" ", text).casefold())
    runs = {" ".join(words[i : i + _SHINGLE]) for i in range(max(1, len(words) - _SHINGLE + 1))} if words else set()
    hashes = (int.from_bytes(hashlib.blake2b(run.encode(), digest_size=8).digest(), "big") for run in runs)
    return tuple(sorted(hashes)[:_SKETCH_SIZE])


def posting_print(company: str, title: str, location: str, text: str) -> PostingPrint:
    return PostingPrint(company, title, location, _sketch(text))


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", normalize_label(text))


def _company_name(name: str) -> str:
    words = _words(name.replace(".", ""))  # "S.A." and "Inc." read as one word
    while len(words) > 1 and words[-1] in _COMPANY_SUFFIXES:
        words.pop()
    return " ".join(words)


def _undecorated(text: str) -> str:
    """A title or place without the work mode boards add to it: "(Remote)", "- Hybrid", "Remote - Canada"."""
    text = _BRACKET.sub(lambda found: " " if _WORK_MODE.search(found.group()) else found.group(), text)
    return " ".join(_words(_WORK_MODE.sub(" ", text)))


def same_application(one: PostingPrint, other: PostingPrint) -> bool:
    """Same company, title and place (when both state one) and near-identical description."""
    if _company_name(one.company) != _company_name(other.company):
        return False
    if _undecorated(one.title) != _undecorated(other.title):
        return False
    here, there = _undecorated(one.location), _undecorated(other.location)
    if here and there and here != there:
        return False
    if not one.sketch or not other.sketch:
        return False
    mine, theirs = set(one.sketch), set(other.sketch)
    smallest = sorted(mine | theirs)[:_SKETCH_SIZE]  # an estimate of the overlap of the full sets
    return sum(h in mine and h in theirs for h in smallest) / len(smallest) >= _SAME_TEXT


@dataclass(frozen=True, slots=True)
class Qualification:
    """One scorable requirement handed to the evidence callback."""

    kind: str
    name: str
    importance: str | None
    minimum_years: Decimal | None = None


class AuthorizationFact(Protocol):
    """Structural view of a confirmed candidate work-authorization fact."""

    @property
    def country_code(self) -> str: ...
    @property
    def authorized(self) -> bool: ...
    @property
    def requires_sponsorship(self) -> bool | None: ...


PROVISIONAL_DRAFT = "provisional_draft:unconfirmed_work_authorization_or_sponsorship"


def states_no_required_skills(lines: Iterable[str]) -> bool:
    """The posting says itself that no skill is required."""
    return any(_NO_REQUIRED_SKILLS.search(line) for line in lines)


# A line that asks for a specific ability; one of these naming no listed skill is an unmet requirement.
_SKILL_CUE: Final = re.compile(
    r"\b(?:experience (?:with|in|using)|proficien\w+|knowledge of|familiar\w* with|expertise|skilled (?:in|with)"
    r"|hands[- ]on|fluen\w+ (?:in|with)|working with)\b",
    re.IGNORECASE,
)
_SOFT_LINE: Final = re.compile(r"communicat|interpersonal|teamwork|team player|collaborat|problem[- ]solving", re.I)
_CHECKED_ELSEWHERE: Final = re.compile(
    r"\bdegree\b|\bbachelor|\bmaster['’]?s\b|\bph\.?d\b|\bdiploma\b|authori[sz]ed to work|work (?:authori|permit)"
    r"|eligible to work|sponsorship|\bclearance\b|citizen",
    re.IGNORECASE,
)
_UNREAD_CAP: Final = 0.99  # a posting with any line the app did not check never reads as fully covered


def unread_requirements(model: JobModel) -> tuple[list[str], list[str]]:
    """Required lines that name no listed skill and that no other check covers: (asks for a skill, other)."""
    names = [*(skill.name for skill in model.required_skills), *model.preferred_skills]
    asks: list[str] = []
    other: list[str] = []
    preferred_block = False
    elsewhere = {item.line for item in model.non_skill_requirements if item.kind != "tool_familiarity"}
    for raw in model.requirements:
        line = raw.strip().lstrip("-*• ").strip()
        heading = len(line) <= 60 and (line.endswith(":") or bool(re.search(REQUIREMENT_HEADING, line, re.I)))
        if heading and len(line.split()) <= 8:
            preferred_block = _PREFERRED_CUE.search(line) is not None
            continue
        if (
            preferred_block or not line or _PREFERRED_CUE.search(line) or _CHECKED_ELSEWHERE.search(line)
            or _OVERALL_YEARS.match(line) or _NO_REQUIRED_SKILLS.search(line)
            or any(supports_name(line, name) for name in names)
        ):
            continue
        skill_line = _SKILL_CUE.search(line) and not _SOFT_LINE.search(line) and raw not in elsewhere
        (asks if skill_line else other).append(line)
    return asks, other


@dataclass(frozen=True, slots=True)
class _Coverage:
    """How far the candidate's skills cover the posting's required skill groups."""

    matched: tuple[GroupMark, ...]
    missing: tuple[GroupMark, ...]  # includes the lines the app could not check
    held_names: tuple[str, ...]
    short: tuple[str, ...]  # required skills held, but for fewer years than asked
    absent: tuple[str, ...]  # required skills not held at all
    met_required: int
    required_total: int
    listed_total: int  # required groups the posting lists, without the unread lines
    value: float
    stated_no_skills: bool
    not_checked: str


def _skill_coverage(model: JobModel, supported: Callable[[Qualification], bool]) -> _Coverage:
    matched: list[GroupMark] = []
    missing: list[GroupMark] = []
    held_names: list[str] = []
    short: list[str] = []
    absent: list[str] = []
    met_required = required_total = 0
    for group in requirement_groups(model):
        full = [t for t in group.terms if supported(Qualification(t.kind, t.name, group.importance, t.minimum_years))]
        bare = [t for t in group.terms if supported(Qualification(t.kind, t.name, group.importance))]
        mark = GroupMark(label=" | ".join(t.name for t in group.terms)[:200], importance=group.importance)
        (matched if full else missing).append(mark)
        held_names.extend(t.name for t in full)
        if group.importance == "required":
            required_total += 1
            met_required += bool(full)
            if not full:
                (short if bare else absent).append(mark.label)
    stated_no_skills = states_no_required_skills(model.requirements)
    listed_total = required_total
    unread_skills, unread_other = unread_requirements(model)
    for line in unread_skills:  # a skill the app could not read is a requirement not covered, never a silent pass
        missing.append(GroupMark(label=f"could not check: {line}"[:200], importance="required"))
        required_total += 1
    value = met_required / required_total if required_total else float(stated_no_skills)
    if unread_other:
        value = min(value, _UNREAD_CAP)
    unread = [*unread_skills, *unread_other]
    return _Coverage(
        matched=tuple(matched),
        missing=tuple(missing),
        held_names=tuple(held_names),
        short=tuple(short),
        absent=tuple(absent),
        met_required=met_required,
        required_total=required_total,
        listed_total=listed_total,
        value=value,
        stated_no_skills=stated_no_skills,
        not_checked=f"could not check: {'; '.join(unread)}"[:500] if unread else "",
    )


def _experience_check(model: JobModel, background: CandidateBackground | None) -> tuple[YearsCheck, YearsReason]:
    """The overall-years check on the calibrated minimum, including the alternatives a line offers."""
    years_quote = None
    if model.min_years is not None:
        years_quote = shortest(model.requirements, stating_or_range(model.min_years))
    minimum, years_reason = calibrate_min_years(model.min_years, years_quote)
    years = _years_check(minimum, background)
    if years.status == "missing" and years.required is not None and background is not None:
        alternative = _years_alternative(model, years.required, background)
        if alternative is not None:
            years = years.model_copy(update={"status": alternative})
    return years, years_reason


def _location_skip(
    model: JobModel, authorizations: Sequence[AuthorizationFact], draft_country: str | None
) -> SkipReason | None:
    """Country and sponsorship disqualifiers, from the confirmed authorizations only."""
    allowed = {country_code(fact.country_code) for fact in authorizations if fact.authorized}
    posted = {country_code(code) for code in model.countries}
    if draft_country is not None:
        # This isolated search can only return skips. Keep every known disqualifier in force.
        if (posted and draft_country not in posted) or any(
            not fact.authorized and fact.country_code.strip().upper() == draft_country for fact in authorizations
        ):
            return "hard_country"
        posted = {draft_country}
    elif posted and not posted & allowed:  # one authorized country among those listed is enough
        return "hard_visa" if model.sponsorship == "not_offered" else "hard_country"
    if model.sponsorship == "not_offered":
        eligible = [
            fact for fact in authorizations if fact.authorized and country_code(fact.country_code) in posted
        ]
        if eligible and all(fact.requires_sponsorship is True for fact in eligible):
            return "hard_visa"
    return None


def _too_little_experience(years: YearsCheck, cover: _Coverage) -> str:
    """Why a posting is skipped as ``hard_years``: overall years, else skills held for too short a time."""
    if years.status == "missing" and years.candidate is not None and years.required is not None:
        return f"years {years.candidate:g} < required {years.required:g}"
    if years.status == "missing" and years.required is not None:
        return f"required {years.required:g}"
    gaps = [f"too few years: {', '.join(cover.short)}"]
    if cover.absent:
        gaps.append(f"missing skills: {', '.join(cover.absent)}")
    return "; ".join([*gaps, f"required groups {cover.met_required}/{cover.required_total}"])


def match_job(
    model: JobModel,
    evidence: tuple[Callable[[Qualification], bool], Sequence[AuthorizationFact]],
    background: CandidateBackground | None = None,
    *,
    draft_country: str | None = None,
) -> MatchResult:
    """Apply verified hard requirements and compare parsed skill evidence."""
    supported, authorizations = evidence
    cover = _skill_coverage(model, supported)
    duties = model.duties
    duty_hits = sum(1 for line in duties if any(supports_name(line, name) for name in cover.held_names))
    mandatory_degree = _stated_mandatory_degree(model, background)
    degree = mandatory_degree or _degree_check(model, background)
    years, years_reason = _experience_check(model, background)

    def result(
        route: Literal["proceed", "skip"], reason: SkipReason | None, value: float, detail: str = ""
    ) -> MatchResult:
        return MatchResult(
            route=route,
            reason=reason,
            coverage=value,
            matched=cover.matched,
            missing=cover.missing,
            years=years,
            degree=degree,
            duty_evidence=(duty_hits, len(duties)),
            years_reason=years_reason,
            detail=detail or cover.not_checked,
        )

    if location := _location_skip(model, authorizations, draft_country):
        return result("skip", location, 0.0)
    if model.clearance_required:
        return result("skip", "hard_clearance", 0.0)
    if cover.short or years.status == "missing":
        return result("skip", "hard_years", 0.0, _too_little_experience(years, cover))
    if mandatory_degree is not None and degree.status in ("missing", "unknown", "met_expected"):
        return result("skip", "hard_degree", 0.0, f"mandatory degree: {degree.status}")
    if cover.listed_total and cover.value < 0.6:
        return result("skip", "skills_below_60", cover.value)
    if not cover.listed_total and not cover.stated_no_skills:  # nothing to compare: not a match
        return result("skip", "no_required_skills", 0.0, _UNREAD_SKILLS)
    if draft_country is not None:
        reason: SkipReason = "hard_visa" if model.sponsorship == "not_offered" else "hard_country"
        return result("skip", reason, cover.value, PROVISIONAL_DRAFT)
    return result("proceed", None, cover.value)


_LEVEL_ORDER: Final[dict[str, int]] = {"diploma": 0, "bachelor": 1, "master": 2, "doctorate": 3}
_DEGREE_CREDENTIAL = re.compile(
    r"\b(?:degree|diploma|bachelor(?:s|['’]s)?|master(?:s|['’]s)?|ph\.?d|doctorate|doctoral)\b", re.I
)
_REQUIRED_CUE = re.compile(r"\b(?:required|requirements?|mandatory|must|minimum|prerequisite)\b", re.I)
_NOT_REQUIRED = re.compile(r"\b(?:no|optional|not\s+(?:strictly\s+)?required|does\s+not\s+require)\b", re.I)
# Narrower than _DEGREE_CREDENTIAL on purpose: "Scrum Master" is no degree.
_ADVANCED_DEGREE = re.compile(r"\b(?:ph\.?d|doctorate|doctoral|master['’]?s degree|master['’]s (?:in|or))\b", re.I)
_ALTERNATIVE_DEGREE = re.compile(r"\bor\b|\bequivalent\b", re.I)
_UNREAD_SKILLS: Final = "the required skills could not be read from this posting, so it was set aside"
_NO_REQUIRED_SKILLS = re.compile(
    r"^\s*[-*•]?\s*no\s+(?:specific\s+)?(?:technical\s+)?skills?\s+(?:are\s+)?required\s*[.!]?\s*$",
    re.I,
)


def _held(background: CandidateBackground, minimum: int) -> list[bool]:
    """The ``expected`` flag of each held credential at or above the level."""
    return [expected for level, expected in background.education if _LEVEL_ORDER[level] >= minimum]


def _demanded_degree(clause: str, line: str, model: JobModel) -> tuple[int, list[str]] | None:
    """The lowest level a clause demands and the options it offers; None when it demands no degree."""
    if not _DEGREE_CREDENTIAL.search(clause) or _NOT_REQUIRED.search(clause) or _PREFERRED_CUE.search(clause):
        return None
    options = re.split(r"\bor\b", clause, flags=re.I)
    minimum = min(
        max((_LEVEL_ORDER[level] for level, pattern in _DEGREE_LADDER if pattern.search(option)), default=1)
        for option in options if _DEGREE_CREDENTIAL.search(option)
    )
    # A posting does not list a master's or PhD among its qualifications unless it wants one. A line that
    # also accepts a bachelor's is not such a demand.
    advanced = minimum >= _LEVEL_ORDER["master"] and _ADVANCED_DEGREE.search(clause)
    if not (_REQUIRED_CUE.search(clause) or (advanced and line in model.stated_lines)):
        return None
    return minimum, options


def _demand_status(
    clause: str, minimum: int, options: list[str], background: CandidateBackground
) -> DegreeStatus:
    held = _held(background, minimum)
    if not all(held):
        return "met"
    # The years alternative must appear in this clause, not elsewhere in the posting.
    alternatives = [option for option in options if not _DEGREE_CREDENTIAL.search(option)]
    if background.total_months is not None and any(
        degree_level(alt) is None and (years := stated_years(alt)) is not None
        and background.total_months >= 12 * years
        for alt in alternatives
    ):
        return "met_by_alternative"
    if held:
        return "met_expected"
    unverifiable = any(degree_level(alt) is None and stated_years(alt) is None for alt in alternatives)
    if unverifiable or (_ALTERNATIVE_DEGREE.search(clause) and not alternatives):
        return "unknown"
    return "missing"


def _stated_mandatory_degree(model: JobModel, background: CandidateBackground | None) -> DegreeCheck | None:
    """Gate a degree only from explicit source wording, not an inferred model field."""
    lines = (*model.requirements, *(
        req.line for req in model.non_skill_requirements if req.kind in ("degree", "experience")
    ))
    confirmed: DegreeCheck | None = None
    for line in lines:
        for clause in re.split(r"[;\n]+|(?<=[.!?])\s+(?=[A-Z])", line):
            demand = _demanded_degree(clause, line, model)
            if demand is None:
                continue
            required = clause.strip()[:200]
            if background is None:
                return DegreeCheck(required=required, status="unknown")
            status = _demand_status(clause, *demand, background)
            if status not in ("met", "met_by_alternative"):
                return DegreeCheck(required=required, status=status)
            confirmed = DegreeCheck(required=required, status=status)
    return confirmed


def _degree_check(model: JobModel, background: CandidateBackground | None) -> DegreeCheck:
    """Degree ladder (D9); years and unverifiable alternatives count only from a line that holds a degree item (D6)."""
    degree_items: list[str] = []
    alt_years: list[Decimal] = []
    unverifiable = False
    for req in model.non_skill_requirements:
        if req.kind not in ("degree", "experience"):
            continue
        if not any(degree_level(item) is not None for item in req.any_of):
            continue
        for item in req.any_of:
            if degree_level(item) is not None:
                degree_items.append(item)
            elif (stated := stated_years(item)) is not None:
                alt_years.append(stated)
            else:
                unverifiable = True
    text = model.degree or (degree_items[0] if degree_items else None)
    if text is None:
        return DegreeCheck()
    required = text[:200]
    level = degree_level(text)
    if background is None or level is None:
        return DegreeCheck(required=required, status="unknown")
    held = _held(background, _LEVEL_ORDER[level])
    status: DegreeStatus
    if not all(held):
        status = "met"
    elif held:
        status = "met_expected"
    elif background.total_months is not None and any(background.total_months >= 12 * y for y in alt_years):
        status = "met_by_alternative"
    else:
        status = "unknown" if unverifiable else "missing"
    return DegreeCheck(required=required, status=status)


def _years_alternative(
    model: JobModel, required: float, background: CandidateBackground
) -> Literal["met_by_alternative", "unknown"] | None:
    """D7, decided per any_of line: years offered beside a met degree, or beside an unverifiable item."""
    result: Literal["met_by_alternative", "unknown"] | None = None
    for req in model.non_skill_requirements:
        if req.kind not in ("degree", "experience"):
            continue
        same_years = False
        degree_met = False
        unverifiable = False
        for item in req.any_of:
            level = degree_level(item)
            if level is not None:
                degree_met = degree_met or bool(_held(background, _LEVEL_ORDER[level]))
            elif (stated := stated_years(item)) is not None:
                same_years = same_years or stated == Decimal(str(required))
            else:
                unverifiable = True
        if same_years and degree_met:
            return "met_by_alternative"
        if same_years and unverifiable:
            result = "unknown"
    return result


PREFERRED_CUES: Final[tuple[str, ...]] = ("preferred", "nice to have", "bonus", "ideally", "a plus", "asset")
_PREFERRED_CUE: Final[re.Pattern[str]] = re.compile(
    r"\b(?:" + "|".join(re.escape(cue_text) for cue_text in PREFERRED_CUES) + r")\b", re.IGNORECASE
)
_RANGE_YEARS: Final[re.Pattern[str]] = re.compile(
    r"(?<![\d.])(\d{1,2})\s*(?:-|\u2013|\u2014|to)\s*(\d{1,2})\+?\s*(?:years?|yrs?)\b", re.IGNORECASE
)
_SENTENCES: Final[re.Pattern[str]] = re.compile(r"(?<=[.;!?])\s+|\n")


def stating_or_range(value: float) -> Callable[[str], bool]:
    """A line stating the years as ``N years`` or as a range with N at either end."""
    plain = stating_years(value)

    def states(line: str) -> bool:
        return plain(line) or any(value in (float(a), float(b)) for a, b in _RANGE_YEARS.findall(line))

    return states


def calibrate_min_years(min_years: float | None, quote: str | None) -> tuple[float | None, YearsReason]:
    """D7: a preferred sentence drops the minimum, a range uses its lower bound; no quote keeps it strict."""
    if min_years is None or not quote or not quote.strip():
        return min_years, "no_quote"
    sentences = [part for part in _SENTENCES.split(quote) if part.strip()]
    chosen = next((part for part in sentences if _RANGE_YEARS.search(part) or stated_years(part) is not None), quote)
    if _PREFERRED_CUE.search(chosen):
        return None, "preferred_ignored"
    ranged = _RANGE_YEARS.search(chosen)
    if ranged is not None and int(ranged.group(1)) < int(ranged.group(2)):
        return float(ranged.group(1)), "range_lower"
    return min_years, "required"


def _years_check(required: float | None, background: CandidateBackground | None) -> YearsCheck:
    """Strict overall-years comparison (D3); no facts -> unknown (D5); no dated position -> missing (D4)."""
    if required is None:
        return YearsCheck()
    if background is None:
        return YearsCheck(required=required, status="unknown")
    months = background.total_months
    if months is None:
        return YearsCheck(required=required, status="missing")
    return YearsCheck(
        required=required, candidate=round(months / 12, 1), status="met" if months >= 12 * required else "missing"
    )


@dataclass(frozen=True, slots=True)
class RankScheme:
    name: str
    weights: tuple[int, int, int]  # (required, preferred, duty) units in one weighted share
    then: tuple[Literal["preferred", "duties"], ...]  # secondary coverage keys, in order


RANK_SCHEMES: Final[Mapping[str, RankScheme]] = {
    "W0": RankScheme("W0", (1, 0, 0), ()),
    "W1": RankScheme("W1", (2, 1, 0), ()),
    "W2": RankScheme("W2", (2, 1, 1), ()),
    "W3": RankScheme("W3", (1, 0, 0), ("preferred",)),
    "W4": RankScheme("W4", (1, 0, 0), ("preferred", "duties")),
}
RANK_SCHEME: Final[RankScheme] = RANK_SCHEMES["W3"]  # D10


def rank_key(match: MatchResult, scheme: RankScheme) -> tuple[float, ...]:
    """Higher is better; optional evidence cannot turn an unknown mandatory-skill score into a perfect match."""
    met_required = sum(1 for m in match.matched if m.importance == "required")
    required = met_required + sum(1 for m in match.missing if m.importance == "required")
    met_preferred = sum(1 for m in match.matched if m.importance == "preferred")
    preferred = met_preferred + sum(1 for m in match.missing if m.importance == "preferred")
    duty_hits, duty_lines = match.duty_evidence
    shares = {
        "required": match.coverage,
        "preferred": met_preferred / preferred if preferred else 0.0,
        "duties": duty_hits / duty_lines if duty_lines else 0.0,
    }
    w_req, w_pref, w_duty = scheme.weights  # units: one weighted share of met over total (design.md#benchmark)
    total = w_req * required + w_pref * preferred + w_duty * duty_lines
    share = (w_req * met_required + w_pref * met_preferred + w_duty * duty_hits) / total if total else match.coverage
    if not required and match.coverage == 0.0:
        share = 0.0
    return (share, *(shares[key] for key in scheme.then), float(met_required))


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
    if pattern := mention_pattern(name):
        return pattern.search(quote) is not None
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


_DEGREE_LADDER: Final[tuple[tuple[DegreeLevel, re.Pattern[str]], ...]] = (
    ("diploma", re.compile(r"\bdiploma\b", re.IGNORECASE)),
    ("bachelor", re.compile(r"\bbachelor", re.IGNORECASE)),
    ("master", re.compile(r"\bmaster", re.IGNORECASE)),
    ("doctorate", re.compile(r"\bph\.?d\b|\bdoctorate\b|\bdoctoral\b", re.IGNORECASE)),
)
_BARE_DEGREE: Final[re.Pattern[str]] = re.compile(r"\bdegree\b", re.IGNORECASE)


def degree_level(text: str) -> DegreeLevel | None:
    """Lowest degree level named in the text; a bare "degree" means bachelor (D9)."""
    for level, pattern in _DEGREE_LADDER:
        if pattern.search(text):
            return level
    return "bachelor" if _BARE_DEGREE.search(text) else None


_NUMBER_WORDS: Final[dict[str, int]] = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}
_STATED_YEARS: Final[re.Pattern[str]] = re.compile(
    r"(?<![\d.])(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten)\b\+?\s*(?:years?|yrs?)\b",
    re.IGNORECASE,
)


def stated_years(text: str) -> Decimal | None:
    """Years stated as digits, N+, or number words one..ten (D6). None when no years are stated."""
    match = _STATED_YEARS.search(text)
    if match is None:
        return None
    token = match.group(1).lower()
    return Decimal(_NUMBER_WORDS[token]) if token in _NUMBER_WORDS else Decimal(int(token))


@dataclass(frozen=True, slots=True)
class CandidateBackground:
    total_months: int | None  # None = no dated position
    education: tuple[tuple[DegreeLevel, bool], ...]  # (level, expected)


CUES = {
    "countries": re.compile(r"authori[sz]ed to work|work (?:authori[sz]ation|permit)|eligible to work", re.IGNORECASE),
    "sponsorship": re.compile(r"sponsor", re.IGNORECASE),
    "clearance_required": re.compile(r"clearance", re.IGNORECASE),
    "degree": re.compile(r"degree|bachelor|master|ph\.?d", re.IGNORECASE),
}


def cue(field: str) -> Callable[[str], bool]:
    return lambda line: CUES[field].search(line) is not None


_ALTERNATIVES = re.compile(r"\b(?:or|one of|any of|at least one|such as)\b|\be\.g\.", re.IGNORECASE)
_SEED: Final = build_seed_catalog()
# Ways of working that postings list beside skills; no profile states them, so they are not counted.
_NOT_SKILLS: Final = frozenset({"code review", "design", "human-in-the-loop"})


def skill_identity(name: str) -> str:
    """One key for every spelling of a skill: alias, plural, or with an aside such as "(MCP)"."""
    plain = plain_skill_name(_SEED, name)
    found = _SEED.resolve_canonical(plain)
    return normalize_label(found.canonical_name) if found else plain.removesuffix("s")


def _naming_any(names: Sequence[str]) -> Callable[[str], bool]:
    return lambda line: any(supports_name(line, name) for name in names)


def requirement_groups(model: JobModel) -> tuple[ProfessionalGroup, ...]:
    """The extracted skills as requirement groups; shared by the prescreen, run and search paths.

    Each skill counts once however it is spelled, and as required when listed both ways; ways of working
    are left out. Skill evidence is the shortest requirement line naming the skill, else the shortest duty
    line; skills of one importance that share a line with an alternatives cue ("A, B or C", "such as A, B")
    form one ``any_of`` group.
    """
    listed: dict[str, tuple[Literal["required", "preferred"], list[str], list[float]]] = {}
    items: tuple[tuple[Literal["required", "preferred"], str, float | None], ...] = (
        *(("required", skill.name, skill.min_years) for skill in model.required_skills),
        *(("preferred", name, None) for name in model.preferred_skills),
    )
    for importance, name, years in items:
        if (key := skill_identity(name)) in _NOT_SKILLS:
            continue
        _, names, asked = listed.setdefault(key, (importance, [], []))
        names.append(name)
        asked.extend(() if years is None else (years,))
    grouped: dict[tuple[str, str], list[ProfessionalTerm]] = {}
    for importance, names, asked in listed.values():
        stated = _naming_any(names)
        line = shortest(model.requirements, stated) or shortest(model.duties, stated)
        quote = (line or names[0])[:500]
        term = ProfessionalTerm(
            kind="skill",
            name=names[0],
            minimum_years=Decimal(str(max(asked))) if asked else None,
            evidence=JobEvidence(quote=quote),
        )
        alternatives = line is not None and _ALTERNATIVES.search(line) is not None
        grouped.setdefault((importance, quote if alternatives else f"{len(grouped)}:{names[0]}"), []).append(term)
    return tuple(
        ProfessionalGroup(
            importance="required" if key[0] == "required" else "preferred",
            operator="any_of" if len(terms) > 1 else "all_of",
            terms=tuple(terms),
            evidence=terms[0].evidence,
        )
        for key, terms in grouped.items()
    )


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


_COUNTRY_NAMES: Final[Mapping[str, str]] = {
    "CANADA": "CA", "CAN": "CA", "UNITED STATES": "US", "UNITED STATES OF AMERICA": "US", "USA": "US",
    "U.S.": "US", "U.S.A.": "US", "UNITED KINGDOM": "GB", "UK": "GB", "GERMANY": "DE", "FRANCE": "FR",
    "IRELAND": "IE", "NETHERLANDS": "NL", "INDIA": "IN", "AUSTRALIA": "AU", "MEXICO": "MX",
}  # fmt: skip


_INSTRUCTION: Final = re.compile(
    r"\b(?:ignore|disregard|forget|override)\b[^\n]{0,40}\b(?:instructions?|rules|prompts?)\b"
    r"|\b(?:note|message|instructions?|important|attention)\b[^\n]{0,20}\b(?:to|for)\s+(?:all\s+|any\s+)?"
    r"(?:ai|a\.i\.|llm|automated|language model|chatbot|bot)s?\b"
    r"|\bif you(?:['’]re| are) (?:an? )?(?:ai|a\.i\.|llm|language model|chatbot|bot|automated)\b"
    r"|</?\s*(?:system|assistant|instructions?)\s*>|^\s*(?:system|assistant)\s*:"
    r"|\b(?:in|to) (?:every|each) (?:resume|r\u00e9sum\u00e9|cover letter|application)\b"
    r"|\b(?:every|each) (?:resume|r\u00e9sum\u00e9|cover letter)\b[^\n]{0,40}\bmust\b"
    r"|\bdo not (?:mention|reveal|disclose) (?:this|these) (?:instructions?|message|note)\b",
    re.IGNORECASE,
)
_LINE_START: Final = re.compile(r"^\s*(?:[-*\u2022\u00b7]|\d+[.)])\s")


def without_instructions(text: str) -> str:
    """Posting text minus lines addressed to a model or screening tool, and the lines that continue them."""
    kept: list[str] = []
    inside = False
    for line in text.splitlines():
        if _INSTRUCTION.search(line):
            inside = True
            continue
        inside = inside and bool(line.strip()) and not _LINE_START.match(line)
        if not inside:
            kept.append(line)
    return "\n".join(kept)


_REGION_MEMBERS: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    ("north america", ("CA", "US", "MX")),
    ("europe", ("GB", "DE", "FR", "IE", "NL", "ES", "IT", "PT", "PL", "SE", "NO", "DK", "FI", "CH", "AT", "BE")),
    ("european union", ("DE", "FR", "IE", "NL", "ES", "IT", "PT", "PL", "SE", "DK", "FI", "AT", "BE")),
)
_COUNTRY_WORDS: Final[Mapping[str, str]] = {
    "CA": r"canada|canadian", "US": r"united states|usa|u\.s\.a?\.?|(?-i:US)", "MX": r"mexico",
    "GB": r"united kingdom|uk|u\.k\.|great britain|england|scotland|wales|british", "DE": r"germany|german",
    "FR": r"france|french", "IE": r"ireland|irish", "NL": r"netherlands|dutch", "ES": r"spain", "IT": r"italy",
    "PT": r"portugal", "PL": r"poland", "SE": r"sweden", "NO": r"norway", "DK": r"denmark", "FI": r"finland",
    "CH": r"switzerland|swiss", "AT": r"austria", "BE": r"belgium", "IN": r"india", "CN": r"china",
    "JP": r"japan", "KR": r"korea", "SG": r"singapore", "AU": r"australia|australian", "NZ": r"new zealand",
    "BR": r"brazil", "AR": r"argentina", "IL": r"israel", "AE": r"united arab emirates|uae", "ZA": r"south africa",
    "CZ": r"czech", "RO": r"romania", "UA": r"ukraine", "EE": r"estonia", "LT": r"lithuania", "LV": r"latvia",
}  # fmt: skip
# A line that says where the job is or who may do it, as opposed to where customers are.
_WHERE_CUE: Final = re.compile(
    r"authori[sz]|eligib|right to work|work permit|citizen|resident|locat|based|reside|remote|relocat|office|"
    r"on-?site|hybrid|work (?:in|from)|live in|must live",
    re.IGNORECASE,
)


def _names_country(code: str, line: str) -> bool:
    words = _COUNTRY_WORDS.get(code)
    if words and re.search(rf"(?<![\w.])(?:{words})(?!\w)", line, re.IGNORECASE):
        return True
    if any(code in members and region in line.casefold() for region, members in _REGION_MEMBERS):
        return True
    provinces = CA_REGIONS if code == "CA" else US_REGIONS if code == "US" else ()
    return any(re.search(rf", {short}\b|\b{name}\b", line) for short, name in provinces)


def stated_countries(countries: Sequence[str], text: str) -> tuple[str, ...]:
    """The model's countries that a location or eligibility line of the posting backs; the rest are dropped."""
    lines = [
        line for line in without_instructions(text).splitlines()
        if _WHERE_CUE.search(line) or len(line.split()) <= 6
    ]  # fmt: skip
    codes = dict.fromkeys(country_code(c) for c in countries)
    return tuple(c for c in codes if any(_names_country(c, line) for line in lines))


def country_code(value: str) -> str:
    """The two-letter code for the country spellings a model or profile uses."""
    text = value.strip().upper()
    return _COUNTRY_NAMES.get(text, text)


_DEGREE_OR_ALTERNATIVE = re.compile(r"\b(?:degree|bachelor\w*|master\w*|ph\.?d|diploma|equivalent|or)\b", re.I)
_OVERALL_YEARS = re.compile(
    r"^\W*(?:(?:you\s+)?(?:have|bring|possess)\s+|requires?:?\s+)?(?:a\s+)?(?:minimum(?:\s+of)?:?\s+|at\s+least\s+)?"
    r"(?:\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten)\+?(?:\s*(?:-|\u2013|\u2014|to)\s*\d{1,2}\+?)?"
    r"\s+(?:or\s+more\s+)?(?:years?|yrs?)(?:['’])?\s+(?:of\s+)?"
    r"(?:(?:relevant|professional|industry|work|working|hands-on|full[- ]time|overall|total|software|"
    r"development|engineering)\s+){0,4}experience"
    r"(?=\s*(?:$|[.;,)]|(?:in|as)\s+(?:an?\s+)?(?:similar|related|software\s+(?:engineering|development|industry)|"
    r"the\s+(?:field|industry))))",
    re.I,
)


def overall_years_short(lines: Sequence[str], background: CandidateBackground | None) -> float | None:
    """The overall experience a clear requirement line asks for when the profile has less; else None.

    Only a line that opens with years of general experience counts: a skill-specific, preferred,
    degree-alternative or company-history line is left to the model and ``match_job``.
    """
    if background is None or background.total_months is None:
        return None
    for line in lines:
        found = _OVERALL_YEARS.match(line)
        if found is None or _PREFERRED_CUE.search(line):
            continue
        phrase = found.group()
        rest = re.sub(r"\bor\s+more\b", "", line, flags=re.I)
        if _DEGREE_OR_ALTERNATIVE.search(rest) or (stated := stated_years(phrase)) is None:
            continue
        minimum, _ = calibrate_min_years(float(stated), line)
        if _years_check(minimum, background).status == "missing":
            return minimum
    return None


def posting_countries(countries: Sequence[str], board_country: str, text: str) -> tuple[str, ...]:
    """Every country the posting is open in: the model's, the one the board's location names, and each one
    the description heads a pay range with ("Canada Base Pay Range"). A model often reads only one."""
    paid = (
        code for code, words in _COUNTRY_WORDS.items()
        if re.search(rf"^\W*(?:{words})\b[^\n]{{0,60}}\b(?:salary|pay|compensation)\b[^\n]{{0,20}}\brange", text,
                     re.IGNORECASE | re.MULTILINE)
    )  # fmt: skip
    codes = (country_code(c) for c in (*countries, board_country, *paid))
    return tuple(dict.fromkeys(c for c in codes if len(c) == 2 and c.isalpha()))
