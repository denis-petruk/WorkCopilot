"""Contracts and pure steps of the bounded one-posting-at-a-time run pipeline."""

from __future__ import annotations

import asyncio
import hashlib
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, TypeGuard, get_args

from job_automation.jobs.domain.models import (
    AdministrativeRequirement,
    ExperienceRequirement,
    Job,
    JobDescription,
    JobEvidence,
    JobModel,
    JobPostingFacts,
    JobRequirements,
    JobRequirementsSnapshot,
    MatchResult,
    PostingAsks,
    ProviderPosting,
    SkipReason,
)
from job_automation.jobs.domain.policies import (
    EVIDENCE_CHUNKS,
    RANK_SCHEME,
    REQUIREMENT_HEADING,
    CandidateBackground,
    RankScheme,
    country_code,
    former_fingerprints,
    has_alternatives,
    identity_fingerprint,
    inherit_country,
    naming,
    overall_years_short,
    rank_key,
    requirement_groups,
    shortest,
    stating_or_range,
    supports_name,
)
from job_automation.jobs.ports import (
    JobChunks,
    SearchQuery,
)
from job_automation.orchestration.run_edges import (
    PrecheckResult,
    SeenRecord,
    VersionStamp,
    is_reevaluable,
    stamp_differs,
)
from job_automation.shared.ids import stable_id
from job_automation.skills.domain.models import normalize_skill_name

PAGE_SIZE = 10
GREENHOUSE_CANDIDATE_LIMIT = 20  # one ranked batch across all configured public boards


def posting_key(posting: ProviderPosting) -> str:
    """A08 identity: the employer apply key when known, else the facts or board identity."""
    identity = identity_fingerprint(posting)
    if identity is not None:
        return identity.model_dump_json()
    return f"{posting.alias.source.provider}:{posting.alias.source.provider_job_id}"


def former_keys(posting: ProviderPosting) -> tuple[str, ...]:
    """Keys this posting may be stored under from before its host was normalised."""
    return tuple(item.model_dump_json() for item in former_fingerprints(posting))


def unhandled(
    postings: Sequence[ProviderPosting],
    seen: Mapping[str, SeenRecord],
    applied: Callable[[ProviderPosting], bool],
    versions: VersionStamp | None,
) -> tuple[ProviderPosting, ...]:
    """Postings that still need work, by ``precheck_route``: new and re-evaluable first, failed retries after.

    Retries go last so a posting that keeps failing cannot hold the batch. An empty result means nothing is left.
    """
    batch_seen: set[str] = set()
    fresh: list[ProviderPosting] = []
    retries: list[ProviderPosting] = []
    for posting in postings:
        route = precheck_route(posting, batch_seen, seen, applied, versions).route
        if route in ("proceed", "reevaluate"):
            fresh.append(posting)
        elif route == "retry":
            retries.append(posting)
    return (*fresh, *retries)


class Batches:
    """Postings from at most ``max_requests`` pages; the next page only after the last one is used up."""

    def __init__(
        self,
        search: Callable[[SearchQuery], Awaitable[Sequence[ProviderPosting]]],
        query: SearchQuery,
        *,
        max_requests: int,
        backoff: float,
        sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
    ) -> None:
        self._search, self._query, self._max, self._backoff, self._sleep = search, query, max_requests, backoff, sleep
        self.requests = 0
        self.capped = False

    async def pages(self) -> AsyncIterator[tuple[ProviderPosting, ...]]:
        offset = self._query.offset
        while True:
            if self.requests >= self._max:
                self.capped = True
                return
            if self.requests:
                await self._sleep(self._backoff)
            batch = await self._search(self._query.model_copy(update={"offset": offset}))
            self.requests += 1
            yield tuple(batch)
            if self._query.greenhouse_board or len(batch) < PAGE_SIZE:
                # A public board run scores one bounded cross-board pool; other sources paginate.
                return
            offset += PAGE_SIZE


def precheck_route(
    posting: ProviderPosting,
    batch_seen: set[str],
    seen: Mapping[str, SeenRecord],
    applied: Callable[[ProviderPosting], bool],
    versions: VersionStamp | None,
) -> PrecheckResult:
    """Route one posting from its recorded outcome (D16, D17): applied, parked, retry, reevaluate, duplicate."""
    key = posting_key(posting)
    record = next((seen[k] for k in (key, *former_keys(posting)) if k in seen), None)
    if record is not None:
        if record.outcome == "applied":
            return PrecheckResult("applied", None)
        if record.outcome == "parked":
            return PrecheckResult("parked", record.reason)  # D8: the original park reason stays visible
        if record.outcome == "failed":
            return PrecheckResult("retry", None)
        if not (
            record.outcome == "skipped" and is_reevaluable(record.reason) and stamp_differs(record.stamp, versions)
        ):
            return PrecheckResult("duplicate", record.reason)
    if key in batch_seen:
        return PrecheckResult("duplicate", None)
    batch_seen.add(key)
    if applied(posting):
        return PrecheckResult("applied", None)
    return PrecheckResult("proceed" if record is None else "reevaluate", None)


async def resolve_jd(
    posting: ProviderPosting,
    describe: Callable[[ProviderPosting], Awaitable[str | SkipReason]] | None = None,
) -> str | SkipReason:
    """The posting's own description, or a skip reason."""
    if posting.description_issue in ("needs_human", "oversize"):
        return "jd_blocked"
    if posting.description_issue == "deferred":  # D3: the one detail GET runs here, after every pre-JD filter
        return "jd_not_found" if describe is None else await describe(posting)  # no describe: fail closed
    return posting.description or "jd_not_found"  # an inline row is the full post


_SKIPS: frozenset[str] = frozenset(get_args(SkipReason))
def is_skip(value: str) -> TypeGuard[SkipReason]:
    return value in _SKIPS


_CLEARANCE = re.compile(
    # "SC" and "DV" alone are also a state and an abbreviation: they need clearance words next to them
    r"(?-i:\bTS/SCI\b|\b(?:SC|DV)[ -](?=[Cc]lear|[Vv]ett)"
    r"|(?:(?<=[Cc]learance )|(?<=[Cc]learance: )|(?<=[Aa]ctive )|(?<=[Vv]etting ))(?:SC|DV)\b)"
    r"|security clearance|must be an? (?:\w+ )?citizen|citizenship (?:is )?required",
    re.IGNORECASE,
)
_HEADING = re.compile(REQUIREMENT_HEADING, re.I)
_PREFERRED = re.compile(r"nice to have|preferred|bonus|a plus", re.IGNORECASE)
_RELIEF = re.compile(r"\b(?:no|not|without)\b|" + _PREFERRED.pattern, re.IGNORECASE)


@dataclass(frozen=True)
class PrescreenProfile:
    skills: frozenset[str]  # owned skill names as confirmed by the resolver, any case; prescreen normalises them
    has_clearance: bool
    citizenship_confirmed: bool


def _lacks_clearance(chunks: JobChunks, profile: PrescreenProfile) -> bool:
    """A line asks for clearance or citizenship that the profile has no confirmed fact for."""
    for key in EVIDENCE_CHUNKS:
        for line in (r.strip() for r in getattr(chunks, key).splitlines()):
            if (cue := _CLEARANCE.search(line)) and not _RELIEF.search(line):
                citizen = "citizen" in cue.group().casefold()
                if not (profile.citizenship_confirmed if citizen else profile.has_clearance):
                    return True
    return False


def _required_section(lines: Sequence[str]) -> Sequence[str]:
    """The lines from the first real heading to the first preferred one; lines above never count as required."""
    real = (i for i, line in enumerate(lines) if len(line) <= 60 and line[:2] != "- " and _HEADING.search(line))
    headed = lines[next(real, len(lines)) :]
    cut = next((i for i, line in enumerate(headed) if _PREFERRED.search(line)), len(headed))
    return headed[:cut]


def _owns_too_few(required: Sequence[str], section: Sequence[str], skills: frozenset[str]) -> bool:
    have = {normalize_skill_name(s) for s in skills}
    units: dict[str, bool] = {}
    for name in required:
        line = shortest(section, naming(name)) or ""
        unit = line if has_alternatives(line) else name
        units[unit] = units.get(unit, False) or normalize_skill_name(name) in have
    return bool(units) and sum(units.values()) / len(units) < 0.6


def prescreen(
    chunks: JobChunks, profile: PrescreenProfile, background: CandidateBackground | None = None
) -> SkipReason | None:
    """Skip before any model call: a clearance cue with no confirmed fact, too few total years, or an owned
    share of the required skills below 60% (skills offered as alternatives count once)."""
    if _lacks_clearance(chunks, profile):
        return "hard_clearance"
    names = [n.strip() for n in chunks.keywords.split(",") if n.strip()]
    lines = chunks.requirements.splitlines()
    section = _required_section(lines)
    if overall_years_short(section or lines, background) is not None:
        return "hard_years"
    required = [n for n in names if supports_name("\n".join(section), n)]
    return "skills_below_60" if _owns_too_few(required, section, profile.skills) else None


def with_posting_facts(model: JobModel, facts: JobPostingFacts) -> JobModel:
    posting_country = facts.location.country_code if facts.location and facts.location.country_code else ""
    return model.model_copy(
        update={
            "title": facts.title,
            "company": facts.company,
            "countries": inherit_country(model.countries, posting_country),
        }
    )


def _required(
    kind: Literal["work_authorization", "sponsorship", "degree", "license"],
    value: str,
    quote: str | None = None,
    country: str | None = None,
) -> AdministrativeRequirement:
    return AdministrativeRequirement(
        kind=kind, value=value, country_code=country, importance="required",
        evidence=JobEvidence(quote=quote or value),
    )


def model_requirements(model: JobModel) -> JobRequirements:
    """The extracted skills as requirement groups (``requirement_groups``) plus the administrative requirements."""
    groups = requirement_groups(model)
    administrative: list[AdministrativeRequirement] = []
    for raw in model.countries:
        code = country_code(raw)
        if len(code) != 2 or not code.isalpha():
            continue
        administrative.append(_required("work_authorization", f"work authorization in {code}", country=code))
        if model.sponsorship == "not_offered":
            administrative.append(_required("sponsorship", f"no visa sponsorship in {code}", country=code))
    if degree := (model.degree or "").strip()[:500]:
        administrative.append(_required("degree", degree))
    if model.clearance_required:
        administrative.append(_required("license", "security clearance", "security clearance required"))
    experience: tuple[ExperienceRequirement, ...] = ()
    if (years := model.min_years) is not None:
        quote = shortest(model.requirements, stating_or_range(years)) or f"{years:g}+ years of experience"
        experience = (
            ExperienceRequirement(
                kind="general", minimum_years=Decimal(str(years)), importance="required",
                evidence=JobEvidence(quote=quote[:500]),
            ),
        )
    return JobRequirements(
        schema_version=1,
        coverage="requirements_found" if groups or administrative or experience else "none_stated",
        administrative=tuple(administrative),
        professional=groups,
        experience=experience,
    )


def tailoring_job(posting: ProviderPosting, jd_text: str, model: JobModel) -> Job:
    """The pipeline posting as a tailoring input: JD text plus the extracted skills as requirements."""
    source = posting.alias.source
    encoded = jd_text.encode("utf-8")[:131072].decode("utf-8", "ignore")
    description = JobDescription(
        source=source, text=encoded, sha256=hashlib.sha256(encoded.encode()).hexdigest(), sanitizer_version=1
    )
    requirements = model_requirements(model)
    asks = PostingAsks(
        requirement_lines=model.requirements,
        duties=model.duties,
        non_skill=model.non_skill_requirements,
        degree=model.degree,
        min_years=model.min_years,
    )
    return Job(
        asks=asks,
        schema_version=1,
        job_id=stable_id("pipeline-job", posting_key(posting)),
        revision=1,
        canonical_source=source,
        aliases=(posting.alias,),
        fingerprint=identity_fingerprint(posting),  # S35-04: keeps the employer apply URL, so the form opens there
        posting=posting.facts,
        description=description,
        requirements=JobRequirementsSnapshot(
            source=source,
            description_sha256=description.sha256,
            sanitizer_version=1,
            prompt_version="pipeline-job-model",
            model_contract="pipeline",
            requirements=requirements,
        ),
    )


@dataclass(frozen=True)
class Scored:
    """A posting that passed every skip check on its page, with what the tailor step consumes."""

    index: int
    posting: ProviderPosting
    identity: str
    key: str
    jd: str
    model: JobModel
    match: MatchResult


def rank(scored: Sequence[Scored], scheme: RankScheme = RANK_SCHEME) -> list[Scored]:
    """Best rank key first (D10); equal keys keep batch order."""
    return sorted(scored, key=lambda item: ((*(-v for v in rank_key(item.match, scheme)), item.index)))
