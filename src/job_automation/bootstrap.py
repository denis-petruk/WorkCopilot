"""Composition root for the local résumé intake and skill-catalog workflow."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal

from job_automation.candidate.intake_contracts import IntakeReviewState, ReviewPatchCommand
from job_automation.candidate.merge import apply_human_review_patch
from job_automation.candidate.models import ApplicationProfile, Candidate
from job_automation.candidate.service import CandidateIntakeService, utc_now
from job_automation.config import AppSettings
from job_automation.extraction_benchmark import CountingLLMPort
from job_automation.forms.account import AccountService
from job_automation.forms.service import FormError, FormService
from job_automation.forms.submit import SubmissionGate
from job_automation.infrastructure.browser.jd_page import PlaywrightJDPage, locate_jd
from job_automation.infrastructure.credentials import KeyringStore
from job_automation.infrastructure.documents.decoder import LocalDocumentDecoder
from job_automation.infrastructure.employer_text import HttpEmployerText
from job_automation.infrastructure.jobspy_adapter import JobSpyAdapter, LookupRunner
from job_automation.infrastructure.llm.form_answers import LLMFormAnswerer
from job_automation.infrastructure.llm.job_inference import (
    LLMJobModelExtractor,
    LLMJobQueryExpansion,
    LLMJobRequirementsExtractor,
    chunk_jd,
)
from job_automation.infrastructure.llm.ollama import OllamaLLMAdapter
from job_automation.infrastructure.llm.recommend import LLMRecommender
from job_automation.infrastructure.llm.resume_parser import LLMResumeParser
from job_automation.infrastructure.llm.skill_relation_proposer import LLMSkillRelationProposer
from job_automation.infrastructure.llm.tailoring import LLMTailoringWriter
from job_automation.infrastructure.local_lock import (
    AdvisoryLock,
    AsyncSearchLease,
    SerializedLLMPort,
    job_locks,
)
from job_automation.infrastructure.mail import ImapMail
from job_automation.infrastructure.storage.artifact_store import LocalFileArtifactStore
from job_automation.infrastructure.storage.candidate_repo import SQLiteCandidateRepository
from job_automation.infrastructure.storage.document_repo import FileDocumentRepository
from job_automation.infrastructure.storage.form_repo import FileFormRepository
from job_automation.infrastructure.storage.job_repo import SQLiteJobRepository
from job_automation.infrastructure.storage.pipeline_repo import SQLitePipelineRepository
from job_automation.infrastructure.storage.skill_repo import SQLiteSkillRepository
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase, private_directory
from job_automation.jobs.contracts import (
    JobExtractionPort,
    JobQueryExpansionPort,
    JobSearchPort,
    SearchQuery,
)
from job_automation.jobs.models import Job, ProviderPosting
from job_automation.jobs.pipeline import PipelinePorts
from job_automation.jobs.policies import AuthorizationFact, Qualification, identity_fingerprint, normalize_label
from job_automation.jobs.service import JobSearchService
from job_automation.resolve.service import ResolveService
from job_automation.shared.llm import LLMPort
from job_automation.shared.llm_trace import TraceEvent, TracePublisher
from job_automation.skills.resolver import resolve_skill_qualification
from job_automation.skills.service import SkillCatalogService
from job_automation.tailoring.service import TailoringService


@dataclass(frozen=True, slots=True)
class IntakeContainer:
    service: CandidateIntakeService
    skill_service: SkillCatalogService
    repo: SQLiteCandidateRepository
    skill_repo: SQLiteSkillRepository
    db: SQLiteDatabase


@dataclass(frozen=True, slots=True)
class JobSearchContainer:
    service: JobSearchService
    repo: SQLiteJobRepository
    search: JobSearchPort
    db: SQLiteDatabase
    close: Callable[[], None]


@dataclass(frozen=True, slots=True)
class BenchmarkArmExecutors:
    resume_parser: LLMResumeParser
    job_extractor: LLMJobRequirementsExtractor
    observer: CountingLLMPort
    trace_events: list[TraceEvent]


def _shared_extraction_port(
    settings: AppSettings, *, llm_port: LLMPort | None, lock: AdvisoryLock
) -> LLMPort:
    """Share one inference slot across intake, skills and jobs for this data root."""
    if llm_port is not None:
        return llm_port
    return SerializedLLMPort(OllamaLLMAdapter(settings, "MODEL_EXTRACT"), lock)


def build_extraction_pipeline(
    settings: AppSettings,
    *,
    llm_port: LLMPort | None = None,
    trace_publisher: TracePublisher | None = None,
) -> LLMResumeParser:
    return LLMResumeParser(
        llm_port if llm_port is not None else OllamaLLMAdapter(settings, "MODEL_EXTRACT"),
        max_chars=settings.max_extract_chars,
        max_tokens=settings.ollama_num_predict,
        context_limit=settings.llm_num_ctx,
        timeout_s=settings.llm_timeout_s,
        max_retries=settings.max_extract_retries,
        trace_publisher=trace_publisher,
        model_name=settings.model_extract.strip() or "local-extract",
    )


def build_job_requirements_extractor(
    settings: AppSettings,
    *,
    llm_port: LLMPort | None = None,
    trace_publisher: TracePublisher | None = None,
    repair: bool = False,
    skill_names: tuple[str, ...] = (),
) -> LLMJobRequirementsExtractor:
    return LLMJobRequirementsExtractor(
        llm_port if llm_port is not None else OllamaLLMAdapter(settings, "MODEL_EXTRACT"),
        max_chars=settings.max_job_model_chars,
        max_tokens=settings.job_extraction_max_tokens,
        context_limit=settings.llm_num_ctx,
        timeout_s=settings.llm_timeout_s,
        trace_publisher=trace_publisher,
        model_name=settings.model_extract.strip() or "local-extract",
        temperature=settings.ollama_temperature,
        repair=repair,
        skill_names=skill_names,
    )


def build_extraction_benchmark_executors(
    settings: AppSettings,
    *,
    llm_port: LLMPort | None = None,
    trace_publisher: TracePublisher | None = None,
    record_requests: bool = False,
    inference_lock: AdvisoryLock | None = None,
) -> BenchmarkArmExecutors:
    """Wire both delivered extractors behind SerializedLLMPort(CountingLLMPort(...)) without SQLite."""
    base_port = (
        llm_port if llm_port is not None
        else OllamaLLMAdapter(settings, "MODEL_EXTRACT", local_only_transport=True)
    )
    observer = CountingLLMPort(base_port, record_requests=record_requests)
    lock = inference_lock if inference_lock is not None else job_locks(settings.app_data_root)[1]
    serialized_port = SerializedLLMPort(observer, lock)
    captured_events: list[TraceEvent] = []
    publisher = (
        trace_publisher
        if trace_publisher is not None
        else TracePublisher(captured_events.append)
    )
    return BenchmarkArmExecutors(
        resume_parser=build_extraction_pipeline(
            settings,
            llm_port=serialized_port,
            trace_publisher=publisher,
        ),
        job_extractor=build_job_requirements_extractor(
            settings,
            llm_port=serialized_port,
            trace_publisher=publisher,
        ),
        observer=observer,
        trace_events=captured_events,
    )


def build_intake_container(
    settings: AppSettings,
    *,
    llm_port: LLMPort | None = None,
    trace_publisher: TracePublisher | None = None,
    clock: Callable[[], datetime] = utc_now,
) -> IntakeContainer:
    database = SQLiteDatabase(settings.app_data_root / "application.db")
    database.apply_migrations()
    grace = settings.artifact_pending_grace_seconds
    model_name = settings.model_extract.strip() or "local-extract"
    _, inference_lock = job_locks(settings.app_data_root)
    shared_llm = _shared_extraction_port(settings, llm_port=llm_port, lock=inference_lock)
    skill_repo = SQLiteSkillRepository(database)
    skill_service = SkillCatalogService(
        skill_repo,
        proposer=LLMSkillRelationProposer(
            shared_llm,
            max_tokens=settings.ollama_num_predict,
            context_limit=settings.llm_num_ctx,
            timeout_s=settings.llm_timeout_s,
            max_retries=settings.max_extract_retries,
            trace_publisher=trace_publisher,
            model_name=model_name,
        ),
    )
    repo = SQLiteCandidateRepository(database, grace_seconds=grace)
    service = CandidateIntakeService(
        repository=repo,
        artifact_store=LocalFileArtifactStore(settings.app_data_root, grace_seconds=grace),
        decoder=LocalDocumentDecoder(max_bytes=settings.max_resume_bytes, max_pages=settings.max_resume_pages),
        extractor=build_extraction_pipeline(settings, llm_port=shared_llm, trace_publisher=trace_publisher),
        max_extract_chars=settings.max_extract_chars,
        clock=clock,
    )
    skill_service.ensure_seeded()
    service.reconcile_orphan_artifacts()
    return IntakeContainer(service, skill_service, repo, skill_repo, database)


def _candidate_evidence(
    candidates: SQLiteCandidateRepository, skills: SkillCatalogService, today: Callable[[], datetime]
) -> Callable[[], tuple[Callable[[Qualification], bool], tuple[AuthorizationFact, ...]]]:
    """Confirmed candidate facts as a scoring callback; nothing is supported without a candidate."""

    def evidence() -> tuple[Callable[[Qualification], bool], tuple[AuthorizationFact, ...]]:
        found = candidates.get_active_candidate()
        if found is None:
            return (lambda _: False), ()
        candidate, _ = found
        catalog = skills.catalog()
        held = [
            normalize_label(value)
            for value in (
                *(item.credential or "" for item in candidate.education),
                *(item.program or "" for item in candidate.education),
                *(item.name for item in candidate.credentials),
            )
            if value
        ]

        def supported(item: Qualification) -> bool:
            if item.kind in ("degree", "license"):
                return normalize_label(item.name) in held
            result = resolve_skill_qualification(candidate, catalog, item.name, reference_date=today().date())
            if result.status not in ("confirmed_direct", "confirmed_inherited"):
                return False
            if item.minimum_years is None:
                return True
            months = result.experience.min_months
            return months is not None and Decimal(months) >= item.minimum_years * 12

        return supported, tuple(candidate.application_profile.work_authorizations)

    return evidence


def _ready(candidates: SQLiteCandidateRepository, skills: SQLiteSkillRepository) -> Callable[[], str | None]:
    """Why ``run`` cannot start yet: no confirmed candidate or an empty skill catalog."""

    def ready() -> str | None:
        found = candidates.get_active_candidate()
        if found is None or found[0].intake_status != "ready":
            return "run:no_candidate"
        return None if skills.load_catalog().skills else "run:empty_skill_catalog"

    return ready


def build_job_search_container(
    settings: AppSettings,
    *,
    llm_port: LLMPort | None = None,
    trace_publisher: TracePublisher | None = None,
    search_port: JobSearchPort | None = None,
    expansion_port: JobQueryExpansionPort | None = None,
    extraction_port: JobExtractionPort | None = None,
    search_runner: LookupRunner | None = None,
    should_end: Callable[[], bool] | None = None,
    clock: Callable[[], datetime] = utc_now,
) -> JobSearchContainer:
    database = SQLiteDatabase(settings.app_data_root / "application.db")
    database.apply_migrations()
    search_lock, inference_lock = job_locks(settings.app_data_root)
    model_name = settings.model_extract.strip() or "local-extract"
    shared_llm = _shared_extraction_port(settings, llm_port=llm_port, lock=inference_lock)
    search: JobSearchPort
    close: Callable[[], None]
    if search_port is not None:
        search, close = search_port, lambda: None  # the caller owns its search port
    else:
        adapter = JobSpyAdapter(
            timeout_s=settings.job_lookup_timeout_s,
            max_description_bytes=settings.max_job_description_bytes,
            runner=search_runner,
        )
        search, close = adapter, adapter.close
    expansion = expansion_port or LLMJobQueryExpansion(
        shared_llm,
        context_limit=settings.llm_num_ctx,
        timeout_s=settings.llm_timeout_s,
        trace_publisher=trace_publisher,
        model_name=model_name,
    )
    catalog = SQLiteSkillRepository(database).load_catalog()
    skill_names = tuple(name for skill in catalog.skills for name in (skill.canonical_name, *skill.aliases))
    extraction = extraction_port or build_job_requirements_extractor(
        settings,
        llm_port=shared_llm,
        trace_publisher=trace_publisher,
        repair=True,
        skill_names=skill_names,
    )
    repo = SQLiteJobRepository(database)
    service = JobSearchService(
        repository=repo,
        search=search,
        lease=AsyncSearchLease(search_lock),
        extraction=extraction,
        expansion=expansion,
        employer=HttpEmployerText(
            max_bytes=settings.max_job_description_bytes, timeout_s=settings.job_lookup_timeout_s
        ),
        evidence=_candidate_evidence(
            SQLiteCandidateRepository(database), SkillCatalogService(SQLiteSkillRepository(database)), clock
        ),
        should_end=should_end,
        clock=clock,
        max_model_chars=settings.max_job_model_chars,
        chunk_size=settings.job_preparation_chunk_size,
    )
    return JobSearchContainer(
        service=service,
        repo=repo,
        search=search,
        db=database,
        close=close,
    )


@dataclass(frozen=True, slots=True)
class FormsContainer:
    service: FormService
    gate: SubmissionGate
    repo: FileFormRepository


def build_forms_container(
    settings: AppSettings,
    database: SQLiteDatabase,
    *,
    pause: Callable[[str], Awaitable[bool]],
    review: Callable[[tuple[tuple[str, str], ...]], Awaitable[Literal["submit", "changes"]]],
    llm_port: LLMPort | None = None,
) -> FormsContainer:
    """Form model behind the shared inference slot; passwords only in the Keychain, mail only for the current site."""
    _, inference_lock = job_locks(settings.app_data_root)
    llm = llm_port or SerializedLLMPort(OllamaLLMAdapter(settings, "MODEL_FORM"), inference_lock)
    repo = FileFormRepository(settings.app_data_root)
    gate = SubmissionGate(repo)
    candidates = SQLiteCandidateRepository(database)

    def candidate() -> Candidate | None:
        found = candidates.get_active_candidate()
        return None if found is None else found[0]

    keys = KeyringStore()
    mail = ImapMail(settings.mail_host, settings.mail_user, keys)
    account = AccountService(accounts=repo, keys=keys, mail=mail, pause=pause)
    answerer = LLMFormAnswerer(llm, context_limit=settings.llm_num_ctx, timeout_s=settings.llm_timeout_s)
    service = FormService(
        port=answerer, candidate=candidate, repository=repo, gate=gate, pause=pause, review=review,
        account=account, answers=repo.answer,
    )  # fmt: skip
    return FormsContainer(service, gate, repo)


def build_resolve_service(
    settings: AppSettings, database: SQLiteDatabase, forms: FormsContainer, *, llm_port: LLMPort | None = None
) -> ResolveService:
    """Recommendations use the writer model behind the shared slot; country answers go to the confirmed profile."""
    _, inference_lock = job_locks(settings.app_data_root)
    llm = llm_port or SerializedLLMPort(OllamaLLMAdapter(settings, "MODEL_WRITER"), inference_lock)
    candidates = SQLiteCandidateRepository(database)

    def active() -> Candidate | None:
        found = candidates.get_active_candidate()
        return None if found is None else found[0]

    def save_profile(profile: ApplicationProfile) -> None:
        found = candidates.get_active_candidate()
        if found is None:
            raise FormError("forms:no_candidate")
        candidate, review = found
        patch = ReviewPatchCommand(
            candidate_id=candidate.candidate_id, expected_revision=candidate.revision, application_profile=profile
        )
        updated, edited = apply_human_review_patch(
            candidate, review or IntakeReviewState(base_revision=candidate.revision), patch, now=utc_now()
        )
        candidates.save_review_update(candidate=updated, review=edited, expected_revision=candidate.revision)

    return ResolveService(
        forms=forms.service, repository=forms.repo, candidate=active, save_profile=save_profile,
        port=LLMRecommender(llm, context_limit=settings.llm_num_ctx, timeout_s=settings.llm_timeout_s),
    )  # fmt: skip


@dataclass(frozen=True, slots=True)
class TailoringContainer:
    service: TailoringService
    repo: FileDocumentRepository


def build_tailoring_container(
    settings: AppSettings, database: SQLiteDatabase, *, llm_port: LLMPort | None = None
) -> TailoringContainer:
    """Writer model behind the shared inference slot; the candidate is read-only here."""
    _, inference_lock = job_locks(settings.app_data_root)
    llm = llm_port or SerializedLLMPort(OllamaLLMAdapter(settings, "MODEL_WRITER"), inference_lock)
    repo = FileDocumentRepository(settings.app_data_root)
    candidates = SQLiteCandidateRepository(database)

    def candidate() -> Candidate | None:
        found = candidates.get_active_candidate()
        return None if found is None else found[0]

    writer = LLMTailoringWriter(llm, context_limit=settings.llm_num_ctx, timeout_s=settings.llm_timeout_s)
    return TailoringContainer(TailoringService(port=writer, repository=repo, candidate=candidate), repo)


def _pipeline_query(title: str, location: str) -> SearchQuery:
    """``CC`` searches remote; ``City, Region, CC`` searches onsite there. LinkedIn is never a source."""
    parts = [part.strip() for part in location.split(",")]
    if not title.strip() or not parts[-1] or len(parts) not in (1, 3):
        raise ValueError("run:title_and_location_required")
    onsite = len(parts) == 3
    return SearchQuery(
        query_ordinal=0,
        title=title.strip(),
        country_code=parts[-1].upper(),
        city=parts[0] if onsite else None,
        region=parts[1] if onsite else None,
        work_mode="onsite" if onsite else "remote",
        providers=("indeed",),
    )


def build_pipeline_ports(settings: AppSettings, *, title: str, location: str) -> PipelinePorts:
    """Adapters for ``run_pipeline``; nothing here touches the network until the run starts."""
    query = _pipeline_query(title or settings.run_title, location or settings.run_location)
    database = SQLiteDatabase(settings.app_data_root / "application.db")
    database.apply_migrations()
    _, inference_lock = job_locks(settings.app_data_root)
    history, jobs = SQLitePipelineRepository(database), SQLiteJobRepository(database)
    catalog = SQLiteSkillRepository(database).load_catalog()
    skill_names = tuple(name for skill in catalog.skills for name in (skill.canonical_name, *skill.aliases))
    tailoring = build_tailoring_container(settings, database)
    run_id = "run-" + utc_now().strftime("%Y%m%dT%H%M%S")
    root = settings.app_data_root / "output" / run_id

    async def search(request: SearchQuery) -> tuple[ProviderPosting, ...]:
        adapter = JobSpyAdapter(
            timeout_s=settings.job_lookup_timeout_s, max_description_bytes=settings.max_job_description_bytes
        )
        try:
            return (await adapter.search(request)).postings
        finally:
            adapter.close()

    def applied(posting: ProviderPosting) -> bool:
        fingerprint = identity_fingerprint(posting)
        found = jobs.identity_candidates((posting.alias.source,), (fingerprint,) if fingerprint else ())
        return any(job.terminal is not None and job.terminal.status == "APPLIED" for job in found)

    async def tailor(job: Job) -> dict[str, str]:
        pair = await tailoring.service.tailor(job, "advance")
        if pair is None:
            raise ValueError("run:tailoring_skipped")
        return {"resume.txt": pair.resume.text, "letter.txt": pair.letter.text}

    def write(key: str, name: str, data: object) -> None:
        folder = root / key if key else root
        private_directory(folder)
        text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2)
        (folder / name).write_text(text, encoding="utf-8")

    return PipelinePorts(
        run_id=run_id,
        query=query,
        search=search,
        seen=history.seen,
        record=history.record,
        applied=applied,
        jd_page=PlaywrightJDPage(),
        locate_jd=lambda read: locate_jd(read, max_bytes=settings.max_job_description_bytes),
        chunk=lambda text: chunk_jd(text, skill_names),
        extractor=LLMJobModelExtractor(
            _shared_extraction_port(settings, llm_port=None, lock=inference_lock),
            max_tokens=settings.job_extraction_max_tokens,
            context_limit=settings.llm_num_ctx,
            timeout_s=settings.llm_timeout_s,
            model_name=settings.model_extract.strip() or "local-extract",
        ),
        evidence=_candidate_evidence(
            SQLiteCandidateRepository(database), SkillCatalogService(SQLiteSkillRepository(database)), utc_now
        ),
        tailor=tailor,
        write=write,
        ready=_ready(SQLiteCandidateRepository(database), SQLiteSkillRepository(database)),
    )
