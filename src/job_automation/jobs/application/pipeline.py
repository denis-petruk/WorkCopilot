"""Contracts and pure steps of the bounded one-posting-at-a-time run pipeline."""

from __future__ import annotations

import asyncio
import hashlib
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal, TypeGuard, get_args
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
    REQUIREMENT_HEADING,
    AuthorizationFact,
    CandidateBackground,
    Qualification,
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
    FormStepPort,
    InterruptHandler,
    JDPage,
    JobChunks,
    JobModelCache,
    JobModelExtractor,
    OutcomeStore,
    PageRead,
    ResolvePort,
    RunLock,
    RunSession,
    SearchQuery,
    SearchStats,
    SubmitLedger,
)
from job_automation.orchestration.run_edges import (
    LoopStop,
    PrecheckResult,
    SeenRecord,
    VersionStamp,
    is_reevaluable,
    stamp_differs,
)
from job_automation.shared.ids import stable_id
from job_automation.skills.domain.models import normalize_skill_name

if TYPE_CHECKING:
    from job_automation.tailoring.domain.documents import DocumentPair

Step = Literal["search", "precheck", "jd", "extract", "match", "tailor", "tailored", "form"]
FormStatus = Literal["applied", "parked", "cancelled", "not_run"]
PAGE_SIZE = 10
GREENHOUSE_CANDIDATE_LIMIT = 20  # one ranked batch across all configured public boards
_CUT_OFF = re.compile(r"(?:…|\.\.\.|see more)\s*$", re.IGNORECASE)


# mirrors tailoring.domain.documents.GateOutcome; a local alias avoids a cross-layer import
GateOutcome = Literal["passed", "revised", "parked"]


OutcomeStatus = Literal["applied", "parked", "failed", "skipped", "cancelled", "outranked", "site_filtered"]


class PostingOutcome(DomainModel):
    key: str
    last_step: Step
    reason: str | None = None  # parked outcomes carry structural form or document reasons too
    detail: str = ""
    coverage: float | None = None
    resume_flags: tuple[str, ...] = ()
    letter_flags: tuple[str, ...] = ()
    gate: GateOutcome | None = None
    status: OutcomeStatus | Literal["document_ready"] | None = None  # P3: set when the run has an outcome store
    original_reason: str | None = None  # P3: the recorded skip reason a ``duplicate`` route carries (D17)
    matched: int = 0  # P4 (F46): required/preferred groups the candidate covers (a count, never labels)
    missing: int = 0
    documents: tuple[str, ...] = ()  # file names written for this posting
    facts_dropped: int | None = None  # facts the brief could not fit; None = not carried yet (never a fake 0)
    prescreen: bool = False  # the skip came from the pre-screen, before any model call (F48)
    form_site: str = ""  # S35 D2: FormSite.label() of the apply URL at screening ("" = not screened)
    form_site_landed: str = ""  # S35: FormSite.label() of the opened form page ("" = no browser page)


@dataclass(frozen=True)
class TailoredPosting:
    """A tailored posting with the document gate's result (D2, D4); a plain mapping of files is the old path."""

    files: Mapping[str, str | bytes]
    resume_flags: tuple[str, ...]
    letter_flags: tuple[str, ...]
    gate: GateOutcome
    hard: tuple[str, ...]
    gate_calls: int
    pair: DocumentPair | None = None  # P2: the reviewed pair the form step fills from
    facts_dropped: int | None = None  # facts the writer brief left out; None until the gated writer carries it


@dataclass(frozen=True)
class FormOutcome:
    """What the form stage did with one posting: submitted, parked for the human, or cancelled at the review."""

    status: FormStatus
    reasons: tuple[str, ...] = ()


class RunCounts(DomainModel):
    """S35 D6: how many postings reached each stage, so a low tailor count is explained."""

    screened: int = 0
    site_filtered: int = 0
    eligible: int = 0
    tailored: int = 0
    parked: int = 0
    cancelled: int = 0
    applied: int = 0
    duplicates: int = 0  # S41 D3: screened postings skipped as a repeat of an earlier one in this run


class RunReport(DomainModel):
    run_id: str
    last_step: Step
    stopped: Literal["after_tailoring", "after_form", "no_postings", "request_cap", "error", "paused"]
    form_status: FormStatus = "not_run"
    form_reasons: tuple[str, ...] = ()
    error: str = ""
    postings: tuple[PostingOutcome, ...] = ()
    documents: tuple[str, ...] = ()  # "<posting key>/<file name>" of every document written
    jobspy_requests: int = 0
    model_calls: int = 0
    loop_stop: LoopStop | Literal[""] = ""  # S35 D6: why the ranked loop ended ("" = it did not run to an end)
    counts: RunCounts = RunCounts()
    search: SearchStats = SearchStats()  # boards listed/failed, descriptions fetched (counts only)
    # the search held no unhandled posting (on the boards that answered): another run would find nothing
    nothing_left: bool = False
    next_step: str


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


def dedupe_postings(postings: Sequence[PostingOutcome]) -> tuple[PostingOutcome, ...]:
    """One outcome per job key (D7): the last real outcome wins, at the first occurrence's position.

    A later precheck ``duplicate`` (the key was only seen again) never replaces an earlier row.
    """
    latest: dict[str, PostingOutcome] = {}
    for outcome in postings:
        if outcome.key in latest and outcome.last_step == "precheck" and outcome.reason == "duplicate":
            continue
        latest[outcome.key] = outcome  # re-assigning keeps the first insertion position
    return tuple(latest.values())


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

    def resume_at(self, offset: int, requests: int) -> None:
        """Continue after ``requests`` pages already read, starting at ``offset`` (restart of a stored run)."""
        self._query = self._query.model_copy(update={"offset": offset})
        self.requests = requests

    async def __aiter__(self) -> AsyncIterator[ProviderPosting]:
        async for page in self.pages():
            for posting in page:
                yield posting

    async def pages(self) -> AsyncIterator[tuple[ProviderPosting, ...]]:
        offset = self._query.offset
        if self._query.greenhouse_board and offset:
            return  # a resumed run has already saved its one bounded board pool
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


def precheck(
    posting: ProviderPosting,
    batch_seen: set[str],
    seen: dict[str, str],
    applied: Callable[[ProviderPosting], bool],
    versions: VersionStamp | None = None,
) -> SkipReason | None:
    """Legacy string view of ``precheck_route`` (R5): None when the posting proceeds."""
    records = {key: SeenRecord(value, None, None, 0, ()) for key, value in seen.items()}
    key = next((k for k in (posting_key(posting), *former_keys(posting)) if k in seen), posting_key(posting))
    if seen.get(key) == "tailored":  # read rule (D16): applied when the identity says so, else parked
        records[key] = SeenRecord("applied" if applied(posting) else "parked", None, None, 0, ())
    result = precheck_route(posting, batch_seen, records, applied, versions)
    if result.route in ("proceed", "reevaluate"):
        return None
    return "applied" if result.route == "applied" else "duplicate"


def truncated(text: str | None) -> bool:
    """A JobSpy description that is empty, short or visibly cut off."""
    return not text or len(text) < 600 or bool(_CUT_OFF.search(text))


async def resolve_jd(
    posting: ProviderPosting,
    page: JDPage | None,
    locate: Callable[[PageRead], str | SkipReason],
    describe: Callable[[ProviderPosting], Awaitable[str | SkipReason]] | None = None,
) -> str | SkipReason:
    """The JobSpy description when complete, else the located JD (or a skip reason) from ``job_url_direct``."""
    if posting.alias.source.provider == "greenhouse":  # an inline row is the full post; a listed one is deferred
        if posting.description_issue in ("needs_human", "oversize"):
            return "jd_blocked"
        if posting.description_issue == "deferred":  # D3: the one detail GET runs here, after every pre-JD filter
            return "jd_not_found" if describe is None else await describe(posting)  # no describe: fail closed
        return posting.description or "jd_not_found"
    if page is None:  # no non-API source is supported without a JD page port
        return "jd_blocked"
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
    record: Callable[[str, str | None, str, str | None, str], None] | None
    applied: Callable[[ProviderPosting], bool]
    jd_page: JDPage | None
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
    session: RunSession | None = None  # run-scoped scratch objects; None = a private in-memory session
    run_max_postings: int = 1  # tailored postings per run (P1 = one)
    checkpointer: object | None = None  # opaque here (None -> InMemorySaver); keeps langgraph out of jobs/
    interrupts: InterruptHandler | None = None  # P2: answers each pending interrupt; None keeps the legacy form path
    resolver: ResolvePort | None = None  # P3 (D21): the split resolve methods; None = no resolve after the run
    submit_ledger: SubmitLedger | None = None  # P2: reserve before the click; None = an in-memory ledger
    form_steps: FormStepPort | None = None  # P2: the step API; None keeps the legacy `form` callback
    trace: Callable[[dict[str, Any]], None] | None = None  # S41 D8: orchestration-only trace rows; None = no trace
    # (exception, step, posting key, company, title) of a run-stopping failure; company/title only scrub labels
    on_failure: Callable[[BaseException, str, str | None, str | None, str | None], None] | None = None
    revise: Callable[[Job, str], Awaitable[TailoredPosting]] | None = None  # P2: one targeted revision (D26)
    outcomes: OutcomeStore | None = None  # P3: latest outcomes; replaces seen/record in precheck and record
    versions: Callable[[], VersionStamp] | None = None  # P3: current version stamp (D18)
    read: Callable[[str, str], bytes | None] | None = None  # P3: (posting key, file name) -> stored bytes; restart (D5)
    stored_pair: Callable[[str], DocumentPair | None] | None = None  # P3: job id -> the recorded document pair
    # P4-F5: (posting identity, path relative to its run folder) -> bytes of an EARLIER run's stored file, else None
    earlier: Callable[[str, str], bytes | None] | None = None
    # P4b-F7: (earlier posting identity or None for this run, relpath) -> absolute path of that stored file, else None
    locate: Callable[[str | None, str], str | None] | None = None
    on_posting: Callable[[Job | None, DocumentPair | None], None] | None = None  # P4-F3: the posting the graph loaded
    run_lock: RunLock | None = None  # P3 (R8): one run or resume at a time; None = unlocked (tests, benches)
    dispatched_calls: Callable[[], int] | None = None  # P4 (R8): model calls that reached a port; None = logical count
    form_sites: frozenset[str] | None = None  # S35 D3: site kinds to keep after precheck; None = no filter
    no_submit: bool = False  # S35 D13: stop as a cancel before SubmitLedger.reserve
    # manual handoff while the browser session is still open; may answer "submitted", "not_submitted" or "stop"
    on_form_ready: Callable[[], object] | None = None
    owner_submits: bool = False  # the handoff waits for the owner's click: mark the posting before it
    provisional: bool = False  # Unknown eligibility: rank a local draft, never a live or resumable form.
    cache_input_digest: Callable[[JobChunks], str] | None = None  # None: legacy raw posting digest
    # 45a D3: the detail text of a listed (deferred) posting; None = such a posting fails closed as jd_not_found
    describe: Callable[[ProviderPosting], Awaitable[str | SkipReason]] | None = None
    search_stats: Callable[[], SearchStats] | None = None  # 45a: boards listed/failed for the report and diary

    max_postings: int | None = None  # opt-in bounded cohort: documents, then a form stage that stops before Submit

    def __post_init__(self) -> None:
        if self.max_postings is not None:
            # S44B: the step-API form stage (session, form_steps, interrupts, handoff) may run; it always stops
            # before Submit because no_submit is required. Nothing durable or submitting is ever wired.
            forbidden = (
                self.jd_page, self.form, self.resolver,
                self.checkpointer, self.submit_ledger, self.outcomes, self.record,
            )
            if (type(self.max_postings) is not int or not 1 <= self.max_postings <= 3
                    or not self.query.greenhouse_board or "," in self.query.greenhouse_board
                    or self.run_max_postings != self.max_postings or not self.no_submit or self.provisional
                    or any(port is not None for port in forbidden)):
                raise ValueError("run:unsafe_document_ports")
        if not self.provisional:
            return
        live = (self.form, self.form_steps, self.interrupts, self.resolver, self.checkpointer, self.on_form_ready)
        if not self.query.greenhouse_board or not self.no_submit or any(port is not None for port in live):
            raise ValueError("run:unsafe_draft_ports")


_SKIPS: frozenset[str] = frozenset(get_args(SkipReason))
Stopped = Literal["after_tailoring", "after_form", "no_postings", "request_cap", "error", "paused"]


def is_skip(value: str) -> TypeGuard[SkipReason]:
    return value in _SKIPS


NEXT_STEPS = {
    "after_tailoring": "Review the résumé and cover letter in output/{run}/{key}/.",
    "after_form:applied": "Submitted. The files that were sent are in output/{run}/{key}/.",
    "after_form:parked": (
        "Parked: finish this application yourself. The reasons are in report.json; files: output/{run}/{key}/."
    ),
    "after_form:no_submit": "Stopped before Submit. No automatic submission was made.",
    "after_form:cancelled": (
        "You cancelled at the review, so nothing was submitted and the posting is not recorded;"
        " the next run offers it again."
    ),
    "paused": "Paused at a review; continue with: python -m job_automation run --resume {run}.",
    "no_postings": "No new posting passed; run again later or change the title or location.",
    "nothing_left": "Nothing left: every matching posting is already handled. Run again when boards add more.",
    "request_cap": "Request cap reached; run again to continue with unseen postings.",
    "error": "Fix the reported error and run again; the failed posting was not recorded.",
    "model_unavailable": "The model service is rate limiting or not answering; run again later. Nothing was recorded.",
    "not_ready": (
        "Finish intake first: python -m job_automation profile, "
        "or python -m job_automation ingest,"
        " python -m job_automation gaps, python -m job_automation confirm."
    ),
}


def _years(value: float | None) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def _years_quote(model: JobModel, years: float) -> str:
    return (shortest(model.requirements, stating_or_range(years)) or f"{years:g}+ years of experience")[:500]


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


def prescreen(
    chunks: JobChunks, profile: PrescreenProfile, background: CandidateBackground | None = None
) -> SkipReason | None:
    """Skip before any model call: a clearance cue with no confirmed fact, too few total years, or an owned
    share of the required skills below 60% (skills offered as alternatives count once)."""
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
    section = headed[:cut]
    if overall_years_short(section or lines, background) is not None:
        return "hard_years"
    units: dict[str, bool] = {}
    for name in required:
        line = shortest(section, naming(name)) or ""
        unit = line if has_alternatives(line) else name
        units[unit] = units.get(unit, False) or normalize_skill_name(name) in have
    return "skills_below_60" if units and sum(units.values()) / len(units) < 0.6 else None


def with_posting_facts(model: JobModel, facts: JobPostingFacts) -> JobModel:
    posting_country = facts.location.country_code if facts.location and facts.location.country_code else ""
    return model.model_copy(
        update={
            "title": facts.title,
            "company": facts.company,
            "countries": inherit_country(model.countries, posting_country),
        }
    )


def model_requirements(model: JobModel) -> JobRequirements:
    """The extracted skills as requirement groups (``requirement_groups``) plus the administrative requirements."""
    groups = requirement_groups(model)
    administrative: list[AdministrativeRequirement] = []
    for raw in model.countries:
        code = country_code(raw)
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


tailoring_job = _tailoring_job  # the graph's tailor node imports the public name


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


async def run_pipeline(ports: PipelinePorts, *, max_requests: int, backoff: float) -> RunReport:
    """One bounded batch: score each page, then tailor in coverage order until the first stop."""
    from job_automation.orchestration.run_graph import run_graph_pipeline  # lazy: keeps langgraph out of jobs/ (D2)

    return await run_graph_pipeline(ports, max_requests=max_requests, backoff=backoff)


async def resume_pipeline(
    ports: PipelinePorts, *, run_id: str | None, max_requests: int = 3, backoff: float = 0.0
) -> RunReport:
    """Continue an unfinished run from its checkpoint (S31-04); ``run_id=None`` takes the latest unfinished one."""
    from job_automation.orchestration.run_graph import resume_graph_pipeline  # lazy, as in ``run_pipeline`` (D2)

    return await resume_graph_pipeline(ports, run_id=run_id, max_requests=max_requests, backoff=backoff)
