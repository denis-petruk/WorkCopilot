"""Composition root for the local résumé intake and skill-catalog workflow."""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal

from job_automation.candidate.intake_contracts import IntakeReviewState, ReviewPatchCommand
from job_automation.candidate.merge import apply_human_review_patch
from job_automation.candidate.models import ApplicationProfile, Candidate
from job_automation.candidate.service import CandidateIntakeService, utc_now
from job_automation.config import AppSettings
from job_automation.forms.account import AccountService
from job_automation.forms.service import FormError, FormService
from job_automation.forms.submit import SubmissionGate
from job_automation.infrastructure.browser.jd_page import PlaywrightJDPage, locate_jd
from job_automation.infrastructure.credentials import KeyringStore
from job_automation.infrastructure.documents.decoder import LocalDocumentDecoder
from job_automation.infrastructure.documents.pdf_writer import render_letter_pdf, render_resume_pdf
from job_automation.infrastructure.employer_text import HttpEmployerText
from job_automation.infrastructure.jobspy_adapter import JobSpyAdapter, LookupRunner
from job_automation.infrastructure.llm.form_answers import LLMFormAnswerer
from job_automation.infrastructure.llm.job_inference import (
    JOB_MODEL_VERSION,
    LLMJobModelExtractor,
    LLMJobQueryExpansion,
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
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase, SQLiteJobModelCache, private_directory
from job_automation.infrastructure.trace_sink import (
    TracingLLMPort,
    build_trace_publisher,
    build_trace_sink,
)
from job_automation.jobs.contracts import (
    JobQueryExpansionPort,
    JobSearchPort,
    SearchQuery,
)
from job_automation.jobs.models import Job, ProviderPosting
from job_automation.jobs.pipeline import JobModelExtractor, PipelinePorts, PrescreenProfile
from job_automation.jobs.policies import AuthorizationFact, Qualification, identity_fingerprint, normalize_label
from job_automation.jobs.service import JobSearchService
from job_automation.resolve.service import ResolveService
from job_automation.shared.llm import LLMPort, ModelRole
from job_automation.shared.llm_trace import TracePublisher
from job_automation.skills.resolver import resolve_skill_qualification
from job_automation.skills.service import SkillCatalogService
from job_automation.tailoring.documents import DocumentPair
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


def _shared_extraction_port(
    settings: AppSettings, *, llm_port: LLMPort | None, lock: AdvisoryLock
) -> LLMPort:
    """Share one inference slot across intake, skills and jobs for this data root."""
    if llm_port is not None:
        return llm_port
    return SerializedLLMPort(OllamaLLMAdapter(settings, "MODEL_EXTRACT"), lock)


def default_trace_publisher(settings: AppSettings) -> TracePublisher | None:
    return build_trace_publisher(settings.app_data_root) if settings.trace_enabled else None


def _traced_llm(
    settings: AppSettings, llm: LLMPort, *, workflow: str, role: ModelRole, model: str
) -> LLMPort:
    if not settings.trace_enabled:
        return llm
    return TracingLLMPort(llm, build_trace_sink(settings.app_data_root), workflow=workflow, role=role, model=model)


def build_extraction_pipeline(
    settings: AppSettings,
    *,
    llm_port: LLMPort | None = None,
    trace_publisher: TracePublisher | None = None,
) -> LLMResumeParser:
    publisher = trace_publisher if trace_publisher is not None else default_trace_publisher(settings)
    return LLMResumeParser(
        llm_port if llm_port is not None else OllamaLLMAdapter(settings, "MODEL_EXTRACT"),
        max_chars=settings.max_extract_chars,
        max_tokens=settings.ollama_num_predict,
        context_limit=settings.llm_num_ctx,
        timeout_s=settings.llm_timeout_s,
        max_retries=settings.max_extract_retries,
        trace_publisher=publisher,
        model_name=settings.model_extract.strip() or "local-extract",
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
    publisher = trace_publisher if trace_publisher is not None else default_trace_publisher(settings)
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
            trace_publisher=publisher,
            model_name=model_name,
        ),
    )
    repo = SQLiteCandidateRepository(database, grace_seconds=grace)
    service = CandidateIntakeService(
        repository=repo,
        artifact_store=LocalFileArtifactStore(settings.app_data_root, grace_seconds=grace),
        decoder=LocalDocumentDecoder(max_bytes=settings.max_resume_bytes, max_pages=settings.max_resume_pages),
        extractor=build_extraction_pipeline(settings, llm_port=shared_llm, trace_publisher=publisher),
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


def _prescreen_profile(
    candidates: SQLiteCandidateRepository,
    skills: SkillCatalogService,
    names: Sequence[str],
    today: Callable[[], datetime],
) -> Callable[[], PrescreenProfile]:
    """Owned skills (confirmed) and clearance/citizenship facts for the deterministic pre-screen."""

    def profile() -> PrescreenProfile:
        found = candidates.get_active_candidate()
        if found is None:
            return PrescreenProfile(frozenset(), False, False)
        candidate, _ = found
        catalog = skills.catalog()
        owned = frozenset(
            n.casefold()
            for n in names
            if resolve_skill_qualification(candidate, catalog, n, reference_date=today().date()).status
            in ("confirmed_direct", "confirmed_inherited")
        )
        clearance = any("clearance" in c.name.casefold() for c in candidate.credentials)
        citizen = any(
            a.authorized and "citizen" in (a.authorization_type or "").casefold()
            for a in candidate.application_profile.work_authorizations
        )
        return PrescreenProfile(owned, clearance, citizen)

    return profile


def _ready(candidates: SQLiteCandidateRepository, skills: SQLiteSkillRepository) -> Callable[[], str | None]:
    """Why ``run`` cannot start yet: no candidate loaded or an empty skill catalog."""

    def ready() -> str | None:
        found = candidates.get_active_candidate()
        if found is None:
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
    extractor: JobModelExtractor | None = None,
    search_runner: LookupRunner | None = None,
    should_end: Callable[[], bool] | None = None,
    clock: Callable[[], datetime] = utc_now,
) -> JobSearchContainer:
    database = SQLiteDatabase(settings.app_data_root / "application.db")
    database.apply_migrations()
    search_lock, inference_lock = job_locks(settings.app_data_root)
    model_name = settings.model_extract.strip() or "local-extract"
    publisher = trace_publisher if trace_publisher is not None else default_trace_publisher(settings)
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
        trace_publisher=publisher,
        model_name=model_name,
    )
    catalog = SQLiteSkillRepository(database).load_catalog()
    skill_names = tuple(name for skill in catalog.skills for name in (skill.canonical_name, *skill.aliases))
    extractor = extractor or LLMJobModelExtractor(
        shared_llm,
        max_tokens=settings.job_extraction_max_tokens,
        context_limit=settings.llm_num_ctx,
        timeout_s=settings.llm_timeout_s,
        trace_publisher=publisher,
        model_name=model_name,
    )
    repo = SQLiteJobRepository(database)
    service = JobSearchService(
        repository=repo,
        search=search,
        lease=AsyncSearchLease(search_lock),
        chunk=lambda text: chunk_jd(text, skill_names),
        extractor=extractor,
        contract=f"{JOB_MODEL_VERSION}|{model_name}|ctx={settings.llm_num_ctx}|max={settings.job_extraction_max_tokens}",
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
    base_llm = llm_port or SerializedLLMPort(OllamaLLMAdapter(settings, "MODEL_FORM"), inference_lock)
    llm = _traced_llm(
        settings, base_llm, workflow="forms", role="MODEL_FORM", model=settings.model_form or "local-form"
    )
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
    base_llm = llm_port or SerializedLLMPort(OllamaLLMAdapter(settings, "MODEL_WRITER"), inference_lock)
    llm = _traced_llm(
        settings, base_llm, workflow="resolve", role="MODEL_WRITER", model=settings.model_writer or "local-writer"
    )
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
    base_llm = llm_port or SerializedLLMPort(OllamaLLMAdapter(settings, "MODEL_WRITER"), inference_lock)
    llm = _traced_llm(
        settings, base_llm, workflow="tailoring", role="MODEL_WRITER", model=settings.model_writer or "local-writer"
    )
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


def build_run_form_stage(
    settings: AppSettings,
    *,
    pause: Callable[[str], Awaitable[bool]],
    review: Callable[[tuple[tuple[str, str], ...]], Awaitable[Literal["submit", "changes"]]],
) -> tuple[FormsContainer, TailoringContainer]:
    """The form and tailoring services ``run`` hands its tailored posting to, on the same app database."""
    database = SQLiteDatabase(settings.app_data_root / "application.db")
    return (
        build_forms_container(settings, database, pause=pause, review=review),
        build_tailoring_container(settings, database),
    )


def document_files(pair: DocumentPair, *, company: str, role: str, today: date | None = None) -> dict[str, str | bytes]:
    """The four files of one tailored posting: the text of each document and its PDF."""
    letter = render_letter_pdf(
        pair.letter.text, pair.resume.text, company=company, role=role, today=today or date.today()
    )
    return {
        "resume.txt": pair.resume.text,
        "letter.txt": pair.letter.text,
        "resume.pdf": render_resume_pdf(pair.resume.text),
        "letter.pdf": letter,
    }


def _write_private(path: Path, data: str | bytes) -> None:
    """Owner-only atomic write; a symlink at the target path is refused."""
    if path.is_symlink():
        raise OSError("write:symlink_refused")
    raw = data.encode("utf-8") if isinstance(data, str) else data
    fd, tmp_name = tempfile.mkstemp(prefix="." + path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as output:
            output.write(raw)
            output.flush()
            os.fsync(output.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


_SEARCH_DOWN = frozenset({"unavailable", "timeout", "rate_limited", "needs_human"})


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
    run_id = "run-" + utc_now().strftime("%Y%m%dT%H%M%S%fZ")
    root = settings.app_data_root / "output" / run_id
    adapters: list[JobSpyAdapter] = []  # one per run, created on the first search

    async def search(request: SearchQuery) -> tuple[ProviderPosting, ...]:
        if not adapters:
            adapters.append(
                JobSpyAdapter(
                    timeout_s=settings.job_lookup_timeout_s, max_description_bytes=settings.max_job_description_bytes
                )
            )
        result = await adapters[0].search(request)
        statuses = {item.status for item in result.coverage}
        if not result.postings and statuses and statuses <= _SEARCH_DOWN:
            detail = f" ({adapters[0].last_error})" if adapters[0].last_error else ""
            raise ValueError(f"run:search_unavailable:{sorted(statuses)[0]}{detail}")
        return result.postings

    def close() -> None:
        for adapter in adapters:
            adapter.close()

    def applied(posting: ProviderPosting) -> bool:
        fingerprint = identity_fingerprint(posting)
        found = jobs.identity_candidates((posting.alias.source,), (fingerprint,) if fingerprint else ())
        return any(job.terminal is not None and job.terminal.status == "APPLIED" for job in found)

    async def tailor(job: Job) -> dict[str, str | bytes]:
        pair = await tailoring.service.tailor(job, "advance")
        if pair is None:
            raise ValueError("run:tailoring_skipped")
        posting = job.posting
        return document_files(pair, company=posting.company, role=posting.title)  # PDFs render before any write

    created = False

    def write(key: str, name: str, data: object) -> None:
        nonlocal created
        if not created:
            private_directory(root, exist_ok=False)  # a run folder is never shared with another run
            created = True
        folder = root / key if key else root
        private_directory(folder)
        text = data if isinstance(data, (str, bytes)) else json.dumps(data, ensure_ascii=False, indent=2)
        _write_private(folder / name, text)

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
            trace_publisher=default_trace_publisher(settings),
            model_name=settings.model_extract.strip() or "local-extract",
        ),
        evidence=_candidate_evidence(
            SQLiteCandidateRepository(database), SkillCatalogService(SQLiteSkillRepository(database)), utc_now
        ),
        tailor=tailor,
        write=write,
        ready=_ready(SQLiteCandidateRepository(database), SQLiteSkillRepository(database)),
        close=close,
        profile=_prescreen_profile(
            SQLiteCandidateRepository(database),
            SkillCatalogService(SQLiteSkillRepository(database)),
            skill_names,
            utc_now,
        ),
        cache=SQLiteJobModelCache(database),
        prompt_version=JOB_MODEL_VERSION,
    )
