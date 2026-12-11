"""Contracts and pure steps of the bounded one-posting-at-a-time run pipeline."""

from __future__ import annotations

import asyncio
import hashlib
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, Literal, Protocol, get_args
from urllib.parse import urlsplit

from pydantic import ConfigDict, Field, StringConstraints

from job_automation.jobs.contracts import SearchQuery
from job_automation.jobs.models import (
    AdministrativeRequirement,
    DomainModel,
    ExperienceRequirement,
    Job,
    JobDescription,
    JobEvidence,
    JobRequirements,
    JobRequirementsSnapshot,
    ProfessionalGroup,
    ProfessionalTerm,
    ProviderPosting,
)
from job_automation.jobs.policies import AuthorizationFact, Qualification, identity_fingerprint, match_job
from job_automation.shared.errors import CandidateNotReadyError, DomainError, ExtractionInvalid
from job_automation.shared.ids import stable_id

SkipReason = Literal[
    "duplicate",
    "applied",
    "jd_unreachable",
    "jd_blocked",
    "jd_not_found",
    "extraction_invalid",
    "hard_country",
    "hard_visa",
    "hard_clearance",
    "hard_years",
    "skills_below_60",
]
Step = Literal["search", "precheck", "jd", "extract", "match", "tailor", "tailored"]
PAGE_SIZE = 10
_CUT_OFF = re.compile(r"(?:…|\.\.\.|see more)\s*$", re.IGNORECASE)


class JobChunks(DomainModel):
    about_company: str = ""
    responsibilities: str = ""
    requirements: str = ""
    skills: str = ""
    keywords: str = ""
    unlabeled: str = ""


_Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class SkillReq(DomainModel):
    name: _Name
    min_years: float | None = Field(default=None, ge=0)


class JobModel(DomainModel):
    model_config = ConfigDict(extra="forbid", strict=False, frozen=True, hide_input_in_errors=True)

    title: str = ""
    company: str = ""
    countries: tuple[str, ...] = ()
    sponsorship: Literal["offered", "not_offered", ""] = ""
    clearance_required: bool = False
    min_years: float | None = Field(default=None, ge=0)
    required_skills: tuple[SkillReq, ...] = ()
    preferred_skills: tuple[_Name, ...] = ()
    requirements: tuple[str, ...] = ()
    degree: str | None = None


class MatchResult(DomainModel):
    route: Literal["proceed", "skip"]
    reason: SkipReason | None = None
    coverage: float
    unchecked: tuple[str, ...] = ()


class PostingOutcome(DomainModel):
    key: str
    last_step: Step
    reason: SkipReason | None = None
    detail: str = ""


class RunReport(DomainModel):
    run_id: str
    last_step: Step
    stopped: Literal["after_tailoring", "no_postings", "request_cap", "error"]
    error: str = ""
    postings: tuple[PostingOutcome, ...] = ()
    jobspy_requests: int = 0
    model_calls: int = 0
    next_step: str


class PageRead(DomainModel):
    status: int | None
    final_url: str
    challenge: bool = False
    password_field: bool = False
    blocks: tuple[str, ...] = ()  # article, main, section, body texts in that order


class JDPage(Protocol):
    async def read(self, url: str) -> PageRead: ...


class JobModelExtractor(Protocol):
    async def extract(self, chunks: JobChunks) -> JobModel: ...


def posting_key(posting: ProviderPosting) -> str:
    """A08 identity: the employer apply key when known, else the facts or board identity."""
    identity = identity_fingerprint(posting)
    if identity is not None:
        return identity.model_dump_json()
    return f"{posting.alias.source.provider}:{posting.alias.source.provider_job_id}"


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

    async def __aiter__(self) -> AsyncIterator[ProviderPosting]:
        offset = self._query.offset
        while True:
            if self.requests >= self._max:
                self.capped = True
                return
            if self.requests:
                await self._sleep(self._backoff)
            batch = await self._search(self._query.model_copy(update={"offset": offset}))
            self.requests += 1
            for posting in batch:
                yield posting
            if len(batch) < PAGE_SIZE:  # a short page means the provider has no more
                return
            offset += PAGE_SIZE


def precheck(
    posting: ProviderPosting,
    batch_seen: set[str],
    seen: dict[str, str],
    applied: Callable[[ProviderPosting], bool],
) -> SkipReason | None:
    """Skip a posting already handled in this batch or recorded, or one already applied to."""
    key = posting_key(posting)
    if seen.get(key) == "tailored":
        return "applied"
    if key in batch_seen or key in seen:
        return "duplicate"
    batch_seen.add(key)
    return "applied" if applied(posting) else None


def truncated(text: str | None) -> bool:
    """A JobSpy description that is empty, short or visibly cut off."""
    return not text or len(text) < 600 or bool(_CUT_OFF.search(text))


async def resolve_jd(
    posting: ProviderPosting, page: JDPage, locate: Callable[[PageRead], str | SkipReason]
) -> str | SkipReason:
    """The JobSpy description when complete, else the located JD (or a skip reason) from ``job_url_direct``."""
    if not truncated(posting.description):
        return str(posting.description)
    if posting.description_issue in ("needs_human", "oversize"):  # withheld by the sanitizer: never re-read
        return "jd_blocked"
    url = urlsplit(posting.apply_url or "")
    if url.scheme not in ("http", "https") or not url.hostname:
        return "jd_unreachable"
    return locate(await page.read(url.geturl()))


@dataclass(frozen=True, slots=True)
class PipelinePorts:
    run_id: str
    query: SearchQuery
    search: Callable[[SearchQuery], Awaitable[Sequence[ProviderPosting]]]
    seen: Callable[[Sequence[str]], dict[str, str]]
    record: Callable[[str, str | None, str, str | None, str], None]
    applied: Callable[[ProviderPosting], bool]
    jd_page: JDPage
    locate_jd: Callable[[PageRead], str | SkipReason]
    chunk: Callable[[str], JobChunks]
    extractor: JobModelExtractor
    evidence: Callable[[], tuple[Callable[[Qualification], bool], Sequence[AuthorizationFact]]]
    tailor: Callable[[Job], Awaitable[dict[str, str]]]  # document file name -> text
    write: Callable[[str, str, object], None]  # (posting key or "", file name, JSON data or text)
    sleep: Callable[[float], Awaitable[object]] = asyncio.sleep
    ready: Callable[[], str | None] = lambda: None  # a not-ready reason such as "run:no_candidate"


_SKIPS = frozenset(get_args(SkipReason))
_NEXT = {
    "after_tailoring": "Review the résumé and cover letter in output/{run}/{key}/.",
    "no_postings": "No new posting passed; run again later or change the title or location.",
    "request_cap": "Request cap reached; run again to continue with unseen postings.",
    "error": "Fix the reported error and run again; the failed posting was not recorded.",
    "not_ready": (
        "Finish intake first: python -m job_automation profile, or python -m job_automation.intake_cli ingest,"
        " python -m job_automation gaps, python -m job_automation.intake_cli confirm."
    ),
}


def _years(value: float | None) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def model_requirements(model: JobModel) -> JobRequirements:
    """The extracted skills as requirement groups; shared by the run and search paths."""
    lists: tuple[tuple[Literal["required", "preferred"], tuple[tuple[str, float | None], ...]], ...] = (
        ("required", tuple((skill.name, skill.min_years) for skill in model.required_skills)),
        ("preferred", tuple((name, None) for name in model.preferred_skills)),
    )
    groups = tuple(
        ProfessionalGroup(
            importance=importance,
            operator="all_of",
            terms=(
                ProfessionalTerm(
                    kind="skill", name=name, minimum_years=_years(years), evidence=JobEvidence(quote=name[:500])
                ),
            ),
            evidence=JobEvidence(quote=name[:500]),
        )
        for importance, items in lists
        for name, years in items
    )
    administrative: list[AdministrativeRequirement] = []
    for raw in model.countries:
        code = raw.strip().upper()
        if len(code) != 2 or not code.isalpha():
            continue
        quote = f"work authorization in {code}"
        administrative.append(
            AdministrativeRequirement(
                kind="work_authorization", value=quote, country_code=code, importance="required",
                evidence=JobEvidence(quote=quote),
            )
        )
        if model.sponsorship == "not_offered":
            text = f"no visa sponsorship in {code}"
            administrative.append(
                AdministrativeRequirement(
                    kind="sponsorship", value=text, country_code=code, importance="required",
                    evidence=JobEvidence(quote=text),
                )
            )
    quote = (model.degree or "").strip()[:500]
    if quote:
        administrative.append(
            AdministrativeRequirement(
                kind="degree", value=quote, importance="required", evidence=JobEvidence(quote=quote),
            )
        )
    if model.clearance_required:
        administrative.append(
            AdministrativeRequirement(
                kind="license", value="security clearance", importance="required",
                evidence=JobEvidence(quote="security clearance required"),
            )
        )
    experience = (
        (
            ExperienceRequirement(
                kind="general", minimum_years=_years(model.min_years), importance="required",
                evidence=JobEvidence(quote=f"{model.min_years:g}+ years of experience"),
            ),
        )
        if model.min_years is not None
        else ()
    )
    return JobRequirements(
        schema_version=1,
        coverage="requirements_found" if groups or administrative or experience else "none_stated",
        administrative=tuple(administrative),
        professional=groups,
        experience=experience,
    )


def _tailoring_job(posting: ProviderPosting, jd_text: str, model: JobModel) -> Job:
    """The pipeline posting as a tailoring input: JD text plus the extracted skills as requirements."""
    source = posting.alias.source
    encoded = jd_text.encode("utf-8")[:131072].decode("utf-8", "ignore")
    description = JobDescription(
        source=source, text=encoded, sha256=hashlib.sha256(encoded.encode()).hexdigest(), sanitizer_version=1
    )
    full = model_requirements(model)
    requirements = JobRequirements(
        schema_version=1,
        coverage="requirements_found" if full.professional else "none_stated",
        administrative=(),
        professional=full.professional,
        experience=(),
    )
    return Job(
        schema_version=1,
        job_id=stable_id("pipeline-job", posting_key(posting)),
        revision=1,
        canonical_source=source,
        aliases=(posting.alias,),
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


async def run_pipeline(ports: PipelinePorts, *, max_requests: int, backoff: float) -> RunReport:
    """One bounded batch, one posting at a time, until the first tailored posting. At most 2 model calls each."""
    batches = Batches(ports.search, ports.query, max_requests=max_requests, backoff=backoff, sleep=ports.sleep)
    outcomes: list[PostingOutcome] = []
    batch_seen: set[str] = set()
    calls, stopped, error, key = 0, "no_postings", "", ""
    step: Step = "search"
    evidence, next_step = None, ""
    try:
        if (not_ready := ports.ready()) is not None:
            next_step = _NEXT["not_ready"]
            raise CandidateNotReadyError(not_ready)
        async for posting in batches:
            identity = posting_key(posting)
            key = hashlib.sha256(identity.encode()).hexdigest()[:12]
            step = "precheck"
            detail = ""
            reason = precheck(posting, batch_seen, ports.seen([identity]), ports.applied)
            if reason is None:
                step = "jd"
                jd = await resolve_jd(posting, ports.jd_page, ports.locate_jd)
                reason = jd if jd in _SKIPS else None  # type: ignore[assignment]
            if reason is None:
                facts = posting.facts
                ports.write(key, "jd.json", {"title": facts.title, "company": facts.company, "text": jd})
                chunks = ports.chunk(jd)
                ports.write(key, "chunks.json", chunks.model_dump())
                step, calls = "extract", calls + 1
                try:
                    model = await ports.extractor.extract(chunks)
                except ExtractionInvalid as exc:
                    reason, detail = "extraction_invalid", exc.code
                    if exc.raw:
                        ports.write(key, "extract_raw.txt", exc.raw)
            if reason is None:
                ports.write(key, "job.json", model.model_dump(mode="json"))
                step, evidence = "match", evidence or ports.evidence()
                match = match_job(model, evidence)
                ports.write(key, "match.json", match.model_dump(mode="json"))
                reason = match.reason
            if reason is None:
                job = _tailoring_job(posting, jd, model)
                step, calls = "tailor", calls + 1
                for name, text in (await ports.tailor(job)).items():
                    ports.write(key, name, text)
                step, stopped = "tailored", "after_tailoring"
            outcomes.append(PostingOutcome(key=key, last_step=step, reason=reason, detail=detail))
            ports.record(identity, posting.apply_url, "skipped" if reason else "tailored", reason, ports.run_id)
            if stopped == "after_tailoring":
                break
        else:
            stopped = "request_cap" if batches.capped else "no_postings"
    except Exception as exc:  # JobSpy or tailoring failure: stop, the posting stays unrecorded
        stopped, error = "error", type(exc).__name__
        if isinstance(exc, DomainError):  # coded messages only; other errors can carry input text or URLs
            error = f"{error}: {str(exc)[:200]}"
    report = RunReport(
        run_id=ports.run_id,
        last_step=step,
        stopped=stopped,  # type: ignore[arg-type]
        error=error,
        postings=tuple(outcomes),
        jobspy_requests=batches.requests,
        model_calls=calls,
        next_step=next_step or _NEXT[stopped].format(run=ports.run_id, key=key),
    )
    ports.write("", "report.json", report.model_dump(mode="json"))
    return report
