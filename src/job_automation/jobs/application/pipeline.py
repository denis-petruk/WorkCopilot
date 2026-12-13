"""Contracts and pure steps of the bounded one-posting-at-a-time run pipeline."""

from __future__ import annotations

import asyncio
import hashlib
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, TypeGuard, get_args
from urllib.parse import urlsplit

from job_automation.jobs.domain.models import (
    AdministrativeRequirement,
    DomainModel,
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
    AuthorizationFact,
    CandidateBackground,
    Qualification,
    RankScheme,
    identity_fingerprint,
    match_job,
    rank_key,
    requirement_groups,
    shortest,
    stating_years,
    supports_name,
)
from job_automation.jobs.ports import JDPage, JobChunks, JobModelCache, JobModelExtractor, PageRead, SearchQuery
from job_automation.shared.errors import CandidateNotReadyError, DomainError, ExtractionInvalid, error_text
from job_automation.shared.ids import stable_id
from job_automation.skills.domain.models import normalize_skill_name

Step = Literal["search", "precheck", "jd", "extract", "match", "tailor", "tailored", "form"]
FormStatus = Literal["applied", "parked", "cancelled", "not_run"]
PAGE_SIZE = 10
_CUT_OFF = re.compile(r"(?:…|\.\.\.|see more)\s*$", re.IGNORECASE)


# mirrors tailoring.domain.documents.GateOutcome; a local alias avoids a cross-layer import
GateOutcome = Literal["passed", "revised", "parked"]


class PostingOutcome(DomainModel):
    key: str
    last_step: Step
    reason: SkipReason | None = None
    detail: str = ""
    coverage: float | None = None
    resume_flags: tuple[str, ...] = ()
    letter_flags: tuple[str, ...] = ()
    gate: GateOutcome | None = None


@dataclass(frozen=True)
class TailoredPosting:
    """A tailored posting with the document gate's result (D2, D4); a plain mapping of files is the old path."""

    files: Mapping[str, str | bytes]
    resume_flags: tuple[str, ...]
    letter_flags: tuple[str, ...]
    gate: GateOutcome
    hard: tuple[str, ...]
    gate_calls: int


@dataclass(frozen=True)
class FormOutcome:
    """What the form stage did with one posting: submitted, parked for the human, or cancelled at the review."""

    status: FormStatus
    reasons: tuple[str, ...] = ()


class RunReport(DomainModel):
    run_id: str
    last_step: Step
    stopped: Literal["after_tailoring", "after_form", "no_postings", "request_cap", "error"]
    form_status: FormStatus = "not_run"
    form_reasons: tuple[str, ...] = ()
    error: str = ""
    postings: tuple[PostingOutcome, ...] = ()
    documents: tuple[str, ...] = ()  # "<posting key>/<file name>" of every document written
    jobspy_requests: int = 0
    model_calls: int = 0
    next_step: str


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
        async for page in self.pages():
            for posting in page:
                yield posting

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
    tailor: Callable[[Job], Awaitable[Mapping[str, str | bytes] | TailoredPosting]]  # file name -> text or PDF bytes
    write: Callable[[str, str, object], None]  # (posting key or "", file name, JSON data or text)
    sleep: Callable[[float], Awaitable[object]] = asyncio.sleep
    ready: Callable[[], str | None] = lambda: None  # a not-ready reason such as "run:no_candidate"
    form: Callable[[Job, str], Awaitable[FormOutcome]] | None = None  # the apply stage; None stops after tailoring
    close: Callable[[], None] = lambda: None  # releases the run's resources, called once in ``finally``
    profile: Callable[[], PrescreenProfile] | None = None  # owned skills and clearance; None skips the pre-screen
    background: Callable[[], CandidateBackground] | None = None  # None = years and degree stay unknown (D5)
    rank_scheme: RankScheme = RANK_SCHEME  # benchmark comparison only (D17); production keeps the default
    cache: JobModelCache | None = None
    prompt_version: str = ""  # cache key part


_SKIPS: frozenset[str] = frozenset(get_args(SkipReason))
_Stopped = Literal["after_tailoring", "after_form", "no_postings", "request_cap", "error"]


def _is_skip(value: str) -> TypeGuard[SkipReason]:
    return value in _SKIPS


_NEXT = {
    "after_tailoring": "Review the résumé and cover letter in output/{run}/{key}/.",
    "after_form:applied": "Submitted. The files that were sent are in output/{run}/{key}/.",
    "after_form:parked": (
        "Parked: finish this application yourself. The reasons are in report.json; files: output/{run}/{key}/."
    ),
    "after_form:cancelled": (
        "You cancelled at the review, so nothing was submitted and the posting is not recorded;"
        " the next run offers it again."
    ),
    "no_postings": "No new posting passed; run again later or change the title or location.",
    "request_cap": "Request cap reached; run again to continue with unseen postings.",
    "error": "Fix the reported error and run again; the failed posting was not recorded.",
    "not_ready": (
        "Finish intake first: python -m job_automation profile, "
        "or python -m job_automation ingest,"
        " python -m job_automation gaps, python -m job_automation confirm."
    ),
}


def _years(value: float | None) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def _years_quote(model: JobModel, years: float) -> str:
    return (shortest(model.requirements, stating_years(years)) or f"{years:g}+ years of experience")[:500]


_CLEARANCE = re.compile(
    r"(?-i:\b(?:TS/SCI|DV|SC)\b)|security clearance|must be an? (?:\w+ )?citizen|citizenship (?:is )?required",
    re.IGNORECASE,
)
_HEADING = re.compile(r"requirement|qualific|must have|what you bring|nice to have|prefer|who you are|about you", re.I)
_PREFERRED = re.compile(r"nice to have|preferred|bonus|a plus", re.IGNORECASE)
_RELIEF = re.compile(r"\b(?:no|not|without)\b|" + _PREFERRED.pattern, re.IGNORECASE)


@dataclass(frozen=True)
class PrescreenProfile:
    skills: frozenset[str]  # owned skill names as confirmed by the resolver, any case; prescreen normalises them
    has_clearance: bool
    citizenship_confirmed: bool


def prescreen(chunks: JobChunks, profile: PrescreenProfile) -> SkipReason | None:
    """Skip before any model call on a clearance cue with no confirmed fact, or an owned share below 60%."""
    text = [r.strip() for key in EVIDENCE_CHUNKS for r in getattr(chunks, key).splitlines() if r.strip()]
    for line in text:
        if (cue := _CLEARANCE.search(line)) and not _RELIEF.search(line):
            if not (profile.citizenship_confirmed if "citizen" in cue.group().casefold() else profile.has_clearance):
                return "hard_clearance"
    names = [n.strip() for n in chunks.keywords.split(",") if n.strip()]
    lines = chunks.requirements.splitlines()
    real = (i for i, line in enumerate(lines) if len(line) <= 60 and line[:2] != "- " and _HEADING.search(line))
    start = next(real, len(lines))
    headed = lines[start:]  # signal lines above any real heading never count as required
    cut = next((i for i, line in enumerate(headed) if _PREFERRED.search(line)), len(headed))
    required = [n for n in names if supports_name("\n".join(headed[:cut]), n)]
    have = {normalize_skill_name(s) for s in profile.skills}
    owned = sum(normalize_skill_name(n) in have for n in required)
    return "skills_below_60" if required and owned / len(required) < 0.6 else None


def with_posting_facts(model: JobModel, facts: JobPostingFacts) -> JobModel:
    return model.model_copy(update={"title": facts.title, "company": facts.company})


def model_requirements(model: JobModel) -> JobRequirements:
    """The extracted skills as requirement groups (``requirement_groups``) plus the administrative requirements."""
    groups = requirement_groups(model)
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
                evidence=JobEvidence(quote=_years_quote(model, model.min_years)),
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
class _Scored:
    """A posting that passed every skip check on its page, with what the tailor step consumes."""

    index: int
    posting: ProviderPosting
    identity: str
    key: str
    jd: str
    model: JobModel
    match: MatchResult


def rank(scored: Sequence[_Scored], scheme: RankScheme = RANK_SCHEME) -> list[_Scored]:
    """Best rank key first (D10); equal keys keep batch order."""
    return sorted(scored, key=lambda item: ((*(-v for v in rank_key(item.match, scheme)), item.index)))


async def run_pipeline(ports: PipelinePorts, *, max_requests: int, backoff: float) -> RunReport:
    """One bounded batch: score each page, then tailor in coverage order until the first stop."""
    if ports.cache is not None and not ports.prompt_version:
        raise ValueError("a job model cache needs a prompt_version")
    batches = Batches(ports.search, ports.query, max_requests=max_requests, backoff=backoff, sleep=ports.sleep)
    outcomes: list[PostingOutcome] = []
    documents: list[str] = []
    batch_seen: set[str] = set()
    calls, error, key = 0, "", ""
    form = FormOutcome("not_run")
    stopped: _Stopped = "no_postings"
    step: Step = "search"
    evidence, next_step = None, ""
    try:
        if (not_ready := ports.ready()) is not None:
            next_step = _NEXT["not_ready"]
            raise CandidateNotReadyError(not_ready)
        profile = ports.profile() if ports.profile else None
        background = ports.background() if ports.background else None  # read once per run, like evidence
        async for page in batches.pages():
            scored: list[_Scored] = []
            for index, posting in enumerate(page):
                identity = posting_key(posting)
                key = hashlib.sha256(identity.encode()).hexdigest()[:12]
                step = "precheck"
                detail = ""
                reason = precheck(posting, batch_seen, ports.seen([identity]), ports.applied)
                if reason is None:
                    step = "jd"
                    jd = await resolve_jd(posting, ports.jd_page, ports.locate_jd)
                    reason = jd if _is_skip(jd) else None
                if reason is None:
                    facts = posting.facts
                    ports.write(key, "jd.json", {"title": facts.title, "company": facts.company, "text": jd})
                    chunks = ports.chunk(jd)
                    ports.write(key, "chunks.json", chunks.model_dump())
                    step = "extract"
                    reason = prescreen(chunks, profile) if profile else None
                    digest = hashlib.sha256(jd.encode()).hexdigest()
                    cached = ports.cache.get(digest, ports.prompt_version) if ports.cache and reason is None else None
                    if reason is None and cached is None:
                        calls += 1
                        try:
                            model = await ports.extractor.extract(chunks)
                            if ports.cache:
                                ports.cache.put(digest, ports.prompt_version, model)
                        except ExtractionInvalid as exc:
                            reason, detail = "extraction_invalid", exc.code
                            if exc.raw:
                                ports.write(key, "extract_raw.txt", exc.raw)
                    elif cached is not None:
                        model = cached
                    if reason is None:
                        model = with_posting_facts(model, facts)
                if reason is None:
                    ports.write(key, "job.json", model.model_dump(mode="json"))
                    step, evidence = "match", evidence or ports.evidence()
                    match = match_job(model, evidence, background)
                    ports.write(key, "match.json", match.model_dump(mode="json"))
                    reason = match.reason
                if reason is None:
                    scored.append(_Scored(index, posting, identity, key, jd, model, match))
                    continue
                outcomes.append(PostingOutcome(key=key, last_step=step, reason=reason, detail=detail))
                ports.record(identity, posting.apply_url, "skipped", reason, ports.run_id)
            ranked = rank(scored, ports.rank_scheme)
            if ranked:
                item = ranked[0]
                key = item.key
                job = _tailoring_job(item.posting, item.jd, item.model)
                step, calls = "tailor", calls + 1
                tailored = await ports.tailor(job)
                gated = tailored if isinstance(tailored, TailoredPosting) else None
                files: Mapping[str, str | bytes] = tailored.files if isinstance(tailored, TailoredPosting) else tailored
                calls += gated.gate_calls if gated else 0
                for name, data in files.items():
                    ports.write(key, name, data)
                    documents.append(f"{key}/{name}")
                parked = gated is not None and gated.gate == "parked"
                step, stopped = "tailored", "after_tailoring"
                if gated is not None and parked:  # D15: no browser, no record for a parked posting
                    form = FormOutcome("parked", tuple(f"DOCS:{flag}" for flag in gated.hard))
                    step, stopped = "form", "after_form"
                elif ports.form is not None:
                    step = "form"
                    form = await ports.form(job, key)
                    stopped = "after_form"
                outcomes.append(
                    PostingOutcome(
                        key=key,
                        last_step=step,
                        coverage=item.match.coverage,
                        resume_flags=gated.resume_flags if gated else (),
                        letter_flags=gated.letter_flags if gated else (),
                        gate=gated.gate if gated else None,
                    )
                )
                if form.status != "cancelled" and not parked:  # a cancelled posting is offered again on the next run
                    ports.record(item.identity, item.posting.apply_url, "tailored", None, ports.run_id)
                outcomes.extend(
                    PostingOutcome(key=r.key, last_step="match", reason="outranked", coverage=r.match.coverage)
                    for r in ranked[1:]
                )
            if stopped in ("after_tailoring", "after_form"):
                break
        else:
            stopped = "request_cap" if batches.capped else "no_postings"
    except (DomainError, ValueError, OSError) as exc:  # stop; the posting stays unrecorded. Bugs propagate.
        stopped, error = "error", error_text(exc)
    finally:
        ports.close()
    next_key = f"after_form:{form.status}" if stopped == "after_form" else stopped
    report = RunReport(
        run_id=ports.run_id,
        last_step=step,
        stopped=stopped,
        form_status=form.status,
        form_reasons=form.reasons,
        error=error,
        postings=tuple(outcomes),
        documents=tuple(documents),
        jobspy_requests=batches.requests,
        model_calls=calls,
        next_step=next_step or _NEXT[next_key].format(run=ports.run_id, key=key),
    )
    ports.write("", "report.json", report.model_dump(mode="json"))
    return report
