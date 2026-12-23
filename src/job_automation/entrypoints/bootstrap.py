"""Composition root for the local résumé intake and skill-catalog workflow."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
from collections.abc import Awaitable, Callable, Iterable, Iterator, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from functools import partial
from pathlib import Path
from typing import Literal

import pycountry
from langgraph.checkpoint.sqlite import SqliteSaver

from job_automation.candidate.application.service import CandidateIntakeService, utc_now
from job_automation.candidate.domain.identity import candidate_identifiers
from job_automation.candidate.domain.intake import ROLE_EVIDENCE_REVIEW_CODE, ReviewPatchCommand
from job_automation.candidate.domain.models import ApplicationProfile, Candidate
from job_automation.candidate.domain.work_auth import confirmed_authorizations
from job_automation.entrypoints.config import AppSettings
from job_automation.forms.application.account import AccountService
from job_automation.forms.application.service import FormService
from job_automation.forms.application.service import form_trace as _form_trace
from job_automation.forms.application.submit import SubmissionGate
from job_automation.forms.ports import FormToolLoopPort, MailPort
from job_automation.infrastructure.documents.decoder import LocalDocumentDecoder
from job_automation.infrastructure.documents.pdf_writer import render_letter_pdf, render_resume_pdf
from job_automation.infrastructure.llm.form_answers import LLMFormAnswerer
from job_automation.infrastructure.llm.form_open_writer import FormOpenWriter
from job_automation.infrastructure.llm.http_chat import GroqLLMAdapter, NvidiaLLMAdapter
from job_automation.infrastructure.llm.job_inference import (
    JOB_MODEL_VERSION,
    LLMJobModelExtractor,
    chunk_jd,
    job_model_input_digest,
)
from job_automation.infrastructure.llm.ollama import OllamaLLMAdapter
from job_automation.infrastructure.llm.recommend import LLMRecommender
from job_automation.infrastructure.llm.resume_parser import LLMResumeParser
from job_automation.infrastructure.llm.skill_relation_proposer import LLMSkillRelationProposer
from job_automation.infrastructure.llm.tailoring import LLMTailoringWriter
from job_automation.infrastructure.locking.local_lock import (
    AdvisoryLock,
    SerializedLLMPort,
    job_locks,
)
from job_automation.infrastructure.mail.imap import ImapMail
from job_automation.infrastructure.mail.mcp_mail import FallbackMailPort, McpMailAdapter
from job_automation.infrastructure.search.greenhouse import GreenhouseAdapter
from job_automation.infrastructure.secrets.credentials import KeyringStore
from job_automation.infrastructure.storage.artifact_store import LocalFileArtifactStore
from job_automation.infrastructure.storage.board_catalog import SQLiteBoardCatalog
from job_automation.infrastructure.storage.candidate_repo import CandidateProfileWriter, SQLiteCandidateRepository
from job_automation.infrastructure.storage.document_repo import FileDocumentRepository
from job_automation.infrastructure.storage.form_repo import FileFormRepository
from job_automation.infrastructure.storage.job_repo import SQLiteJobRepository
from job_automation.infrastructure.storage.outcome_repo import SQLiteOutcomeStore, read_latest
from job_automation.infrastructure.storage.pipeline_repo import SQLitePipelineRepository
from job_automation.infrastructure.storage.skill_repo import SQLiteSkillRepository
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase, SQLiteJobModelCache, private_directory
from job_automation.infrastructure.tracing.trace_sink import (
    TracingLLMPort,
    build_trace_publisher,
    build_trace_sink,
)
from job_automation.jobs.application.pipeline import (
    GREENHOUSE_CANDIDATE_LIMIT,
    PipelinePorts,
    PrescreenProfile,
    posting_key,
    unhandled,
)
from job_automation.jobs.domain.models import (
    DegreeLevel,
    JobFingerprint,
    JobSourceKey,
    ProviderPosting,
    SkipReason,
)
from job_automation.jobs.domain.policies import (
    MATCHER_VERSION,
    AuthorizationFact,
    CandidateBackground,
    Qualification,
    degree_level,
    former_fingerprints,
    identity_fingerprint,
    normalize_label,
    place_of,
)
from job_automation.jobs.domain.search_plan import SearchPlan, build_search_plan
from job_automation.jobs.ports import (
    CATALOG_BOARDS,
    PROFILE_TITLE,
    SearchQuery,
    SearchStats,
)
from job_automation.orchestration.form_graph import LangGraphFormToolLoop
from job_automation.orchestration.run_edges import SeenRecord, VersionStamp
from job_automation.orchestration.run_graph import gated_tailor as gated_tailor  # shared with the 07-run bench
from job_automation.orchestration.run_graph import open_sqlite_checkpointer
from job_automation.orchestration.run_graph import owner_revise as owner_revise
from job_automation.resolve.application.service import ResolveService
from job_automation.shared.egress import EgressGuard, Identifiers, loading
from job_automation.shared.errors import CandidateNotReadyError, PersistenceError
from job_automation.shared.llm import LLMPort, LLMToolPort, ModelRole
from job_automation.shared.llm_counting import CountingLLMPort
from job_automation.shared.llm_retry import RetryingLLMPort
from job_automation.shared.llm_trace import PostingAttempts, TracePublisher
from job_automation.skills.application.catalog_names import CatalogSkillNames
from job_automation.skills.application.service import SkillCatalogService
from job_automation.skills.domain.resolver import (
    expand_terms,
    resolve_skill_qualification,
    skill_kin,
    total_experience_months,
)
from job_automation.tailoring.application.service import TailoringService
from job_automation.tailoring.domain.documents import TAILORING_VERSION, DocumentPair


@dataclass(frozen=True, slots=True)
class IntakeContainer:
    service: CandidateIntakeService
    skill_service: SkillCatalogService
    repo: SQLiteCandidateRepository
    skill_repo: SQLiteSkillRepository
    db: SQLiteDatabase


class RunCounters:
    """The counting ports of one built run (R8); ``ports.dispatched_calls`` is this object, so runs never mix."""

    def __init__(self) -> None:
        self.ports: list[CountingLLMPort] = []

    def wrap(self, port: LLMPort) -> LLMPort:
        counting = CountingLLMPort(port)
        self.ports.append(counting)
        return counting

    def __call__(self) -> int:
        return sum(counter.dispatched_calls for counter in self.ports)

    @contextlib.contextmanager
    def collecting(self) -> Iterator[None]:
        """Model ports built inside this block (the run's form stage) join these counters; nothing else does."""
        token = _COLLECTING.set(self)
        try:
            yield
        finally:
            _COLLECTING.reset(token)


_COLLECTING: ContextVar[RunCounters | None] = ContextVar("run_counters_collecting", default=None)


def _counted(port: LLMPort, counters: RunCounters | None) -> LLMPort:
    """The run's port: counted per dispatch, and retried after a rate limit outside the inference slot."""
    target = counters or _COLLECTING.get()
    return RetryingLLMPort(port if target is None else target.wrap(port))


def _ollama(settings: AppSettings, role: ModelRole) -> OllamaLLMAdapter:
    if settings.public_start:
        return OllamaLLMAdapter(settings, role, local_only_transport=True)
    return OllamaLLMAdapter(settings, role)


def _llm_adapter(settings: AppSettings, role: ModelRole) -> LLMPort:
    if settings.llm_provider == "nvidia":
        return NvidiaLLMAdapter(settings, role)
    if settings.llm_provider == "groq":
        return GroqLLMAdapter(settings, role)
    return _ollama(settings, role)


def _known_identifiers(settings: AppSettings) -> Callable[[], Identifiers]:
    """Read on every model call, so a profile saved a moment ago is already covered."""
    def load() -> Identifiers:
        path = settings.app_data_root / "application.db"
        if not path.exists():
            return Identifiers()
        repository = SQLiteCandidateRepository(SQLiteDatabase(path))
        found = repository.get_active_candidate()
        if found is None:
            if repository.has_outdated_profile() and not loading():  # nothing says what to mask
                raise CandidateNotReadyError("candidate:resume_upload_required")
            return Identifiers()
        if found[0].needs_resume_review and not loading():
            raise CandidateNotReadyError("candidate:resume_review_required")  # the guard then sends nothing
        return candidate_identifiers(found[0])

    return load


def _trace_record(settings: AppSettings) -> Callable[[dict[str, object]], None] | None:
    """Where one trace row goes; None with tracing off."""
    return build_trace_sink(settings.app_data_root).record_direct if settings.trace_enabled else None


def _guarded(settings: AppSettings, port: LLMPort) -> EgressGuard:
    """Every model port goes through this: nothing that identifies the candidate leaves in a request."""
    return EgressGuard(port, _known_identifiers(settings), record=_trace_record(settings))


def _model_name(settings: AppSettings, role: ModelRole) -> str:
    return settings.effective_model_name(role) or f"local-{role.removeprefix('MODEL_').casefold()}"


def _shared_extraction_port(
    settings: AppSettings, *, llm_port: LLMPort | None, lock: AdvisoryLock
) -> LLMPort:
    """Share one inference slot across intake, skills and jobs for this data root."""
    if llm_port is not None:
        return _guarded(settings, llm_port)
    return SerializedLLMPort(_guarded(settings, _llm_adapter(settings, "MODEL_EXTRACT")), lock)


def default_trace_publisher(settings: AppSettings) -> TracePublisher | None:
    return build_trace_publisher(settings.app_data_root) if settings.trace_enabled else None


def _traced_role_port(
    settings: AppSettings,
    role: ModelRole,
    workflow: str,
    *,
    llm_port: LLMPort | None = None,
    counters: RunCounters | None = None,
) -> LLMPort:
    """The port of one model role: guarded, behind the shared inference slot, counted, retried and traced.

    A given ``llm_port`` is only guarded and traced.
    """
    if llm_port:
        port: LLMPort = _guarded(settings, llm_port)
    else:
        _, inference_lock = job_locks(settings.app_data_root)
        port = _counted(
            SerializedLLMPort(_guarded(settings, _llm_adapter(settings, role)), inference_lock), counters
        )
    if not settings.trace_enabled:
        return port
    sink = build_trace_sink(settings.app_data_root)
    return TracingLLMPort(port, sink, workflow=workflow, role=role, model=_model_name(settings, role))


def _active_candidate(candidates: SQLiteCandidateRepository) -> Callable[[], Candidate | None]:
    def candidate() -> Candidate | None:
        found = candidates.get_active_candidate()
        return None if found is None else found[0]

    return candidate


def build_extraction_pipeline(
    settings: AppSettings,
    *,
    llm_port: LLMPort | None = None,
    trace_publisher: TracePublisher | None = None,
) -> LLMResumeParser:
    publisher = trace_publisher if trace_publisher is not None else default_trace_publisher(settings)
    return LLMResumeParser(
        _guarded(settings, llm_port if llm_port is not None else _llm_adapter(settings, "MODEL_EXTRACT")),
        max_chars=settings.max_extract_chars,
        max_tokens=settings.ollama_num_predict,
        context_limit=settings.llm_num_ctx,
        timeout_s=settings.llm_timeout_s,
        max_retries=settings.max_extract_retries,
        trace_publisher=publisher,
        model_name=_model_name(settings, "MODEL_EXTRACT"),
    )


def build_intake_container(
    settings: AppSettings,
    *,
    llm_port: LLMPort | None = None,
    trace_publisher: TracePublisher | None = None,
    clock: Callable[[], datetime] = utc_now,
    counters: RunCounters | None = None,
) -> IntakeContainer:
    """The intake services; with ``counters``, every extraction and skill-relation model call is counted there."""
    database = SQLiteDatabase(settings.app_data_root / "application.db")
    database.apply_migrations()
    grace = settings.artifact_pending_grace_seconds
    model_name = _model_name(settings, "MODEL_EXTRACT")
    publisher = trace_publisher if trace_publisher is not None else default_trace_publisher(settings)
    _, inference_lock = job_locks(settings.app_data_root)
    shared_llm = _shared_extraction_port(settings, llm_port=llm_port, lock=inference_lock)
    if counters is not None:
        shared_llm = counters.wrap(shared_llm)
    shared_llm = RetryingLLMPort(shared_llm)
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
        skill_names=lambda: CatalogSkillNames(skill_service.catalog()),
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

        return supported, tuple(confirmed_authorizations(candidate.application_profile))

    return evidence


def _candidate_background(
    candidates: SQLiteCandidateRepository, today: Callable[[], datetime]
) -> Callable[[], CandidateBackground]:
    """Active candidate's total experience and education levels for years and degree checks (S28)."""

    def background() -> CandidateBackground:
        found = candidates.get_active_candidate()
        if found is None:
            return CandidateBackground(None, ())
        candidate, _ = found
        months = total_experience_months(candidate, reference_date=today().date())
        education: list[tuple[DegreeLevel, bool]] = []
        for item in candidate.education:
            level = degree_level(item.credential or item.program or "")
            if level is not None:
                education.append((level, item.end_date_status == "expected"))
        return CandidateBackground(months, tuple(education))

    return background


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


def _ready(
    candidates: SQLiteCandidateRepository, skills: SQLiteSkillRepository, *, confirmed: bool = False
) -> Callable[[], str | None]:
    """Why ``run`` cannot start yet: no candidate loaded or an empty skill catalog."""

    def ready() -> str | None:
        found = candidates.get_active_candidate()
        if found is None:
            return "candidate:resume_upload_required" if candidates.has_outdated_profile() else "run:no_candidate"
        candidate, review = found
        if candidate.needs_resume_review:  # say so once, before any posting is tried
            return "candidate:resume_review_required"
        if confirmed and (candidate.intake_status != "ready" or candidate.confirmed_at is None):
            return "run:unconfirmed_candidate"
        if review is not None and review.role_evidence_requires_review:
            return ROLE_EVIDENCE_REVIEW_CODE
        return None if skills.load_catalog().skills else "run:empty_skill_catalog"

    return ready


INDEED_REMOVED = "run:indeed_removed"


@dataclass(frozen=True, slots=True)
class FormsContainer:
    service: FormService
    gate: SubmissionGate
    repo: FileFormRepository


def _build_mail_port(settings: AppSettings, keys: KeyringStore) -> MailPort:
    """Build MCP primary mail adapter (when enabled) with domain-scoped IMAP fallback."""
    if not settings.mcp_mail_enabled:
        return FallbackMailPort(None, ImapMail(settings.mail_host, settings.mail_user, keys))
    mcp = McpMailAdapter(
        transport=settings.mcp_mail_transport,
        command=settings.mcp_mail_command,
        args=settings.mcp_mail_args,
        url=settings.mcp_mail_url,
        tool_name=settings.mcp_mail_tool_name,
        timeout_s=settings.mcp_mail_timeout_s,
        poll_attempts=settings.mcp_mail_poll_attempts,
        poll_interval_s=settings.mcp_mail_poll_interval_s,
    )
    imap = ImapMail(settings.mail_host, settings.mail_user, keys) if settings.mail_host.strip() else None
    return FallbackMailPort(mcp, imap)


def build_answer_store(settings: AppSettings) -> FileFormRepository:
    """The owner's saved form answers: local files, never part of a model request."""
    return FileFormRepository(settings.app_data_root)


def build_forms_container(
    settings: AppSettings,
    database: SQLiteDatabase,
    *,
    pause: Callable[[str], Awaitable[bool]],
    review: Callable[[tuple[tuple[str, str], ...]], Awaitable[Literal["submit", "changes"]]],
    llm_port: LLMPort | None = None,
    counters: RunCounters | None = None,
    pronouns: Callable[[tuple[str, ...]], str | None] | None = None,
    hand_over: bool = False,
) -> FormsContainer:
    """Form model behind the shared inference slot; passwords only in the Keychain, mail only for the current site."""
    llm = _traced_role_port(settings, "MODEL_FORM", "forms", llm_port=llm_port, counters=counters)
    writer_llm = _traced_role_port(settings, "MODEL_WRITER", "forms", llm_port=llm_port, counters=counters)
    repo = FileFormRepository(settings.app_data_root)
    gate = SubmissionGate(repo)
    candidates = SQLiteCandidateRepository(database, expected_active=settings.expected_candidate)

    account = None
    if not settings.public_start:  # A public form that requires a login stops with ACCOUNT_REQUIRED.
        keys = KeyringStore()
        mail = _build_mail_port(settings, keys)
        account = AccountService(accounts=repo, keys=keys, mail=mail, pause=pause)
    answerer = LLMFormAnswerer(llm, context_limit=settings.llm_num_ctx, timeout_s=settings.llm_timeout_s)
    open_writer = FormOpenWriter(
        writer_llm,
        writer_temperature=settings.writer_temperature,
        max_tokens=settings.ollama_num_predict,
        context_limit=settings.llm_num_ctx,
        timeout_s=settings.llm_timeout_s,
    )
    tool_loop: FormToolLoopPort | None = (
        LangGraphFormToolLoop(llm)
        if (llm_port is None or isinstance(llm_port, LLMToolPort)) and isinstance(llm, LLMToolPort)
        else None
    )
    record = _trace_record(settings)
    service = FormService(
        port=answerer, candidate=_active_candidate(candidates), repository=repo, gate=gate, pause=pause, review=review,
        account=account, answers=repo.answer, term_expander=_term_expander(database),
        trace=None if record is None else _form_trace(record),
        pronoun_prompt=None if pronouns is None else _CallablePronounPrompt(pronouns),
        profile_writer=CandidateProfileWriter(candidates),
        tool_loop=tool_loop,
        open_writer=open_writer,
        hand_over=hand_over,
    )  # fmt: skip
    return FormsContainer(service, gate, repo)


class _CallablePronounPrompt:
    """Adapts the interactive pronoun callable to the form service's ``PronounPrompt`` port."""

    def __init__(self, ask: Callable[[tuple[str, ...]], str | None]) -> None:
        self._ask = ask

    def ask_pronouns(self, options: tuple[str, ...]) -> str | None:
        return self._ask(options)


def _term_expander(database: SQLiteDatabase) -> Callable[[Candidate, Sequence[str]], tuple[str, ...]]:
    """Catalog read per call, like the other bootstrap callbacks; adds owned skills that match a posting term."""

    def expand(candidate: Candidate, terms: Sequence[str]) -> tuple[str, ...]:
        catalog = SQLiteSkillRepository(database).load_catalog()
        return expand_terms(catalog, terms, [s.name for s in candidate.skills])

    return expand


def _term_kin(database: SQLiteDatabase) -> Callable[[Iterable[str]], Mapping[str, frozenset[str]]]:
    """Catalog read per call; alias and implies kin of the given skill names (never related_to)."""

    def kin(terms: Iterable[str]) -> Mapping[str, frozenset[str]]:
        return skill_kin(SQLiteSkillRepository(database).load_catalog(), terms)

    return kin


@dataclass(frozen=True, slots=True)
class TailoringContainer:
    service: TailoringService
    repo: FileDocumentRepository


def build_tailoring_container(
    settings: AppSettings,
    database: SQLiteDatabase,
    *,
    llm_port: LLMPort | None = None,
    counters: RunCounters | None = None,
    document_root: Path | None = None,
) -> TailoringContainer:
    """Writer model behind the shared inference slot; the candidate is read-only here."""
    llm = _traced_role_port(settings, "MODEL_WRITER", "tailoring", llm_port=llm_port, counters=counters)
    repo = FileDocumentRepository(document_root or settings.app_data_root)
    candidates = SQLiteCandidateRepository(database, expected_active=settings.expected_candidate)
    writer = LLMTailoringWriter(llm, context_limit=settings.llm_num_ctx, timeout_s=settings.llm_timeout_s)
    service = TailoringService(
        port=writer, repository=repo, candidate=_active_candidate(candidates),
        term_expander=_term_expander(database), term_kin=_term_kin(database),
    )  # fmt: skip
    return TailoringContainer(service, repo)


def _pipeline_query(title: str, location: str, greenhouse_board: str | None) -> SearchQuery:
    """``CC`` searches the country; ``City, Region, CC`` searches onsite there. Greenhouse is the only source."""
    if greenhouse_board is None:  # a query without a board was an Indeed search
        raise ValueError(INDEED_REMOVED)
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
        providers=("greenhouse",),
        greenhouse_board=greenhouse_board,
    )


def _search_plan(
    candidates: SQLiteCandidateRepository, today: Callable[[], datetime]
) -> SearchPlan | None:
    """The title plan of the active profile; None when it names no title to look for."""
    found = candidates.get_active_candidate()
    if found is None:
        return None
    candidate, _ = found
    plan = build_search_plan(
        [position.title for employer in candidate.employment for position in employer.positions],
        [skill.name for skill in candidate.skills],
        total_experience_months(candidate, reference_date=today().date()),
    )
    return plan if plan.families or plan.own_titles else None


def search_country(candidate: Candidate | None) -> str:
    """Where to search when no location is given. A search scope only, never a claim of work authorization."""
    location = candidate.personal_info.location if candidate else None
    if location and location.country:
        try:
            return str(pycountry.countries.lookup(location.country.strip()).alpha_2)
        except LookupError:
            pass
    return "CA"


def document_run_query(title: str, location: str, board: str | None, limit: int) -> SearchQuery:
    if type(limit) is not int or not 1 <= limit <= 3 or not board or "," in board:
        raise ValueError("run:invalid_document_run")
    query = _pipeline_query(title, location, board)
    if (not all(part.strip() for part in location.split(",")) or not title.isprintable()
            or not location.isprintable() or pycountry.countries.get(alpha_2=query.country_code) is None):
        raise ValueError("run:invalid_document_query")
    return query


def build_run_form_stage(
    settings: AppSettings,
    *,
    pause: Callable[[str], Awaitable[bool]],
    review: Callable[[tuple[tuple[str, str], ...]], Awaitable[Literal["submit", "changes"]]],
    pronouns: Callable[[tuple[str, ...]], str | None] | None = None,
    hand_over: bool = False,
) -> tuple[FormsContainer, TailoringContainer]:
    """The form and tailoring services ``run`` hands its tailored posting to, on the same app database.

    Called inside ``with ports.dispatched_calls.collecting():`` their model calls join that run's counters.
    """
    database = SQLiteDatabase(settings.app_data_root / "application.db")
    return (
        build_forms_container(
            settings, database, pause=pause, review=review, pronouns=pronouns, hand_over=hand_over
        ),
        build_tailoring_container(settings, database),
    )


def _write_private(path: Path, data: str | bytes) -> None:
    """User-only (0600) atomic write; a symlink at the target path is refused."""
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


MAX_RUN_POSTINGS = 5  # `run_max_postings` is validated 1..5 (default 3, D19)


def open_run_state(app_data_root: Path) -> SqliteSaver:
    """The checkpoint file ``<app_data_root>/run-state.db``: dir 0700, file 0600; fail-closed before any search."""
    try:
        private_directory(app_data_root)
        return open_sqlite_checkpointer(app_data_root / "run-state.db")
    except (OSError, sqlite3.Error, PersistenceError):
        raise PersistenceError("run_state:unavailable") from None


def _applied_identity(jobs: SQLiteJobRepository) -> Callable[[str], bool]:
    """Whether a stored posting key (an identity JSON or ``provider:id``) belongs to a terminal APPLIED job."""

    def applied(key: str) -> bool:
        try:
            if key.startswith("{"):
                found = jobs.identity_candidates((), (JobFingerprint.model_validate_json(key),))
            else:
                provider, _, job_id = key.partition(":")
                found = jobs.identity_candidates(
                    (JobSourceKey.model_validate({"provider": provider, "provider_job_id": job_id}),), ()
                )
        except ValueError:
            return False
        return any(job.terminal is not None and job.terminal.status == "APPLIED" for job in found)

    return applied


def _artifact_rows(database: SQLiteDatabase, key: str) -> list[tuple[str, str]]:
    """(run id, folder) of every recorded outcome of a posting that stored files, newest first."""
    with database.transaction(write=False) as connection:
        rows = connection.execute(
            "SELECT run_id, artifact_dir FROM posting_outcomes WHERE posting_key = ? AND artifact_dir IS NOT NULL "
            "ORDER BY id DESC",
            (key,),
        ).fetchall()
    return [(str(row["run_id"]), str(row["artifact_dir"])) for row in rows]


def _jd_file(output: Path, run: str, folder: str) -> Path | None:
    if Path(run).name != run or Path(folder).name != folder:  # a stored name never leaves the output folder
        return None
    return output / run / folder / "jd.json"


def _file_under(output: Path, folder: Path, relpath: str) -> Path | None:
    """A file inside ``folder``; a given name never leaves it and no symlink below ``output`` is followed."""
    parts = Path(relpath).parts
    if not parts or Path(relpath).is_absolute() or ".." in parts:
        return None
    path = folder / relpath
    if any(part.is_symlink() for part in (path, *path.parents) if output in part.parents) or not path.is_file():
        return None
    return path


def _employer_of(database: SQLiteDatabase, output: Path) -> Callable[[str], str]:
    """The company of a recorded posting: read from the ``jd.json`` its latest outcome row points at."""

    def employer(key: str) -> str:
        rows = _artifact_rows(database, key)
        path = _jd_file(output, *rows[0]) if rows else None
        if path is None:
            return ""
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return ""
        company = data.get("company") if isinstance(data, dict) else None
        return company if isinstance(company, str) else ""

    return employer


def _earlier_reader(database: SQLiteDatabase, output: Path) -> Callable[[str, str], bytes | None]:
    """Bytes of a file in the run folder where the posting's latest outcome row stored its artifacts (P4-F5)."""

    def read(identity: str, relpath: str) -> bytes | None:
        rows = _artifact_rows(database, identity)
        if not rows or Path(run := rows[0][0]).name != run:
            return None
        path = _file_under(output, output / run, relpath)
        return None if path is None else path.read_bytes()

    return read


def _recorded_link(run_folder: Path, identity: str) -> dict[str, str]:
    """Link and place of a posting, from the search pages its run stored."""
    for page in sorted(run_folder.glob("batch-*.json")):
        for item in json.loads(page.read_text(encoding="utf-8")):
            posting = ProviderPosting.model_validate_json(json.dumps(item))
            if posting_key(posting) == identity:
                return {"url": posting.apply_url or posting.alias.url, "location": place_of(posting.facts)}
    return {"url": "", "location": ""}


def build_posting_history(database: SQLiteDatabase, output: Path) -> Callable[[str], Mapping[str, str]]:
    """What a recorded posting was (company, title, link, place, text), read from the run folders holding it."""

    def facts(identity: str) -> Mapping[str, str]:
        for run, folder in _artifact_rows(database, identity):
            path = _jd_file(output, run, folder)
            if path is None:
                continue
            try:
                found = json.loads(path.read_text(encoding="utf-8"))
                result = {name: str(found.get(name, "")) for name in ("company", "title", "text")}
                return {**result, **_recorded_link(output / run, identity)}
            except (OSError, ValueError, AttributeError):
                continue
        return {}

    return facts


def _profile_saver(settings: AppSettings) -> Callable[[ApplicationProfile], None]:
    """Save user answers to the application profile through the intake service; built on first use."""

    def save(profile: ApplicationProfile) -> None:
        container = build_intake_container(settings)
        found = container.repo.get_active_candidate()
        if found is None:
            raise PersistenceError("forms:no_candidate")
        candidate = found[0]
        container.service.apply_review_edits(
            ReviewPatchCommand(
                candidate_id=candidate.candidate_id, expected_revision=candidate.revision, application_profile=profile
            )
        )

    return save


def build_resolve_service(
    settings: AppSettings,
    database: SQLiteDatabase,
    outcomes: SQLiteOutcomeStore,
    *,
    counters: RunCounters | None = None,
) -> ResolveService:
    """The resolver behind the graph's resolve node (D21), on the real outcome store; no network until used."""
    async def no_pause(_: str) -> bool:
        return False

    async def no_submit(_: tuple[tuple[str, str], ...]) -> Literal["submit", "changes"]:
        return "changes"  # the graph's form steps own the review; this legacy path never submits

    forms = build_forms_container(settings, database, pause=no_pause, review=no_submit, counters=counters)
    writer = _traced_role_port(settings, "MODEL_WRITER", "resolve", counters=counters)
    return ResolveService(
        forms=forms.service, repository=forms.repo,
        candidate=_active_candidate(SQLiteCandidateRepository(database)), save_profile=_profile_saver(settings),
        port=LLMRecommender(writer, context_limit=settings.llm_num_ctx, timeout_s=settings.llm_timeout_s),
        outcomes=outcomes,
    )  # fmt: skip


_QUERY_FILE = "query.json"


def _stored_query(root: Path) -> SearchQuery | None:
    """The title and location a run was started with, or None when its folder has none (older run)."""
    path = root / _QUERY_FILE
    if path.is_symlink() or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return _pipeline_query(data["title"], data["location"], data.get("greenhouse_board"))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        if str(exc) == INDEED_REMOVED:  # an Indeed-era run folder: refused, not reported as corrupt
            raise
        raise ValueError("run:invalid_stored_query") from None


def _job_model_cache_namespace(settings: AppSettings) -> str:
    """Isolate old raw-JD rows and models extracted under different runtime settings."""
    options = (
        settings.llm_provider, settings.effective_model_name("MODEL_EXTRACT"),
        settings.ollama_host if settings.llm_provider == "ollama" else (
            settings.nvidia_base_url if settings.llm_provider == "nvidia" else settings.groq_base_url
        ),
        settings.public_start, settings.llm_num_ctx, settings.job_extraction_max_tokens,
        settings.ollama_num_predict, settings.ollama_temperature, settings.ollama_reasoning,
        settings.llm_timeout_s, settings.ollama_keep_alive,
    )
    signature = hashlib.sha256(json.dumps(options).encode()).hexdigest()
    return f"canonical-jd-v1:{JOB_MODEL_VERSION}:{signature}"


def _check_run_request(
    settings: AppSettings, run_id: str | None, max_postings: int | None, no_submit: bool
) -> None:
    output = settings.app_data_root / "output"
    if run_id is not None and (
        not run_id or Path(run_id).name != run_id or run_id == ".." or (output / run_id).is_symlink()
    ):
        raise ValueError("run:invalid_id")
    if max_postings is None:
        return
    if not no_submit:  # S44B: a bounded run never reaches Submit, with or without a form
        raise ValueError("run:invalid_document_run")
    if settings.llm_provider == "nvidia" and not settings.trace_enabled:
        raise ValueError("run:attempt_trace_required")
    if run_id is not None:
        raise ValueError("run:documents_not_resumable")


def _shipped_skill_names(database: SQLiteDatabase) -> tuple[str, ...]:
    catalog = SQLiteSkillRepository(database).load_catalog()
    if catalog.skills:  # an existing user gets the shipped catalog before the run stamps its version
        catalog = SkillCatalogService(SQLiteSkillRepository(database)).ensure_seeded()
    return tuple(name for skill in catalog.skills for name in (skill.canonical_name, *skill.aliases))


class _RunFiles:
    """The files of one run, under ``output/<run_id>``."""

    def __init__(
        self, database: SQLiteDatabase, output: Path, run_id: str, *, created: bool, started: dict[str, str]
    ) -> None:
        self._database, self._output, self.root = database, output, output / run_id
        self._created, self._started = created, started

    def write(self, key: str, name: str, data: object) -> None:
        if not self._created:
            private_directory(self.root, exist_ok=False)  # a run folder is never shared with another run
            self._created = True
            _write_private(self.root / _QUERY_FILE, json.dumps(self._started))
        folder = self.root / key if key else self.root
        private_directory(folder)
        text = data if isinstance(data, (str, bytes)) else json.dumps(data, ensure_ascii=False, indent=2)
        _write_private(folder / name, text)

    def stored(self, key: str, name: str) -> bytes | None:
        path = self.root / key / name if key else self.root / name
        if path.is_symlink() or not path.is_file():
            return None
        return path.read_bytes()

    def locate(self, identity: str | None, relpath: str) -> str | None:
        """Absolute path of a stored file of this run (identity None) or of the posting's earlier run folder."""
        folder = self.root
        if identity is not None:
            rows = _artifact_rows(self._database, identity)
            if not rows or Path(run := rows[0][0]).name != run:
                return None
            folder = self._output / run
        path = _file_under(self._output, folder, relpath)
        return None if path is None else str(path.resolve())


class _GreenhouseSearch:
    """The run's one Greenhouse adapter (listing cache, stats, detail GETs), created on first use."""

    def __init__(
        self,
        settings: AppSettings,
        database: SQLiteDatabase,
        candidates: SQLiteCandidateRepository,
        query: SearchQuery,
        fresh: Callable[[Sequence[ProviderPosting]], Sequence[ProviderPosting]],
    ) -> None:
        self._settings, self._database, self._candidates = settings, database, candidates
        self._query, self._fresh = query, fresh
        self._adapter: GreenhouseAdapter | None = None

    def _open(self) -> GreenhouseAdapter:
        if self._adapter is not None:
            return self._adapter
        plan = _search_plan(self._candidates, utc_now) if self._query.title == PROFILE_TITLE else None
        if plan is not None:
            print(f"Searching your profile's titles: {plan.describe()}", file=sys.stderr)
        settings = self._settings
        self._adapter = GreenhouseAdapter(
            plan=plan, unhandled=self._fresh,
            timeout_s=settings.job_lookup_timeout_s, max_description_bytes=settings.max_job_description_bytes,
            page_size=GREENHOUSE_CANDIDATE_LIMIT, sleep=asyncio.sleep,  # the ports' sleep (PipelinePorts default)
            catalog=SQLiteBoardCatalog(self._database), concurrency=settings.greenhouse_concurrency,
        )  # fmt: skip
        return self._adapter

    async def search(self, request: SearchQuery) -> tuple[ProviderPosting, ...]:
        if request.title == PROFILE_TITLE and self._open().plan is None:
            raise ValueError("run:title_required")
        result = await self._open().search(request)  # refuses a query without a board
        statuses = {item.status for item in result.coverage}
        if incomplete := statuses - {"exhausted_supported_search"}:
            cause = ",".join(sorted(incomplete))
            print(f"Greenhouse search incomplete ({cause}).", file=sys.stderr)
            if not result.matched:  # all handled is not a failed search
                raise ValueError(f"run:greenhouse_search_incomplete:{cause}")
        return result.postings

    async def describe(self, posting: ProviderPosting) -> str | SkipReason:
        # D3: never a jd_not_found stub here (not re-evaluable); a resume may reach the JD step before any search
        return await self._open().describe(posting)

    def stats(self) -> SearchStats:
        return self._adapter.stats() if self._adapter else SearchStats()

    def close(self) -> None:
        if self._adapter:
            self._adapter.close()


def _applied_posting(jobs: SQLiteJobRepository) -> Callable[[ProviderPosting], bool]:
    """Whether a searched posting, under its current or an earlier identity, was applied to."""

    def applied(posting: ProviderPosting) -> bool:
        fingerprint = identity_fingerprint(posting)
        prints = (fingerprint, *former_fingerprints(posting)) if fingerprint else ()
        found = jobs.identity_candidates((posting.alias.source,), prints)
        return any(job.terminal is not None and job.terminal.status == "APPLIED" for job in found)

    return applied


class _Run:
    """What one run's ports share; building it opens the database and picks the query, the folder and the id."""

    def __init__(
        self,
        settings: AppSettings,
        *,
        title: str,
        location: str,
        run_id: str | None,
        greenhouse_board: str | None,
        max_postings: int | None,
    ) -> None:
        self.settings, self.max_postings = settings, max_postings
        self.output = settings.app_data_root / "output"
        stored = _stored_query(self.output / run_id) if run_id is not None else None
        self.counters = RunCounters()  # this run's extract, writer and form ports; owned by the ports (no global)
        # A bounded run records nothing durable; otherwise the checkpoint fails closed before any search.
        self.checkpointer = None if max_postings is not None else open_run_state(settings.app_data_root)
        self.database = SQLiteDatabase(settings.app_data_root / "application.db")
        self.database.apply_migrations()
        self.jobs = SQLiteJobRepository(self.database)
        self.skill_names = _shipped_skill_names(self.database)
        self.candidates = SQLiteCandidateRepository(self.database, expected_active=settings.expected_candidate)
        self.skills = SkillCatalogService(SQLiteSkillRepository(self.database))

        given = location or settings.run_location
        if max_postings is not None:
            self.query = document_run_query(title, location, greenhouse_board, max_postings)
        else:
            given = given or search_country(_active_candidate(self.candidates)())
            # A run without a board searches the catalog; a resume keeps its stored query (Indeed-era ones refuse).
            self.query = stored or _pipeline_query(
                title or settings.run_title or PROFILE_TITLE,  # no title: the profile's search plan
                given,
                greenhouse_board or settings.greenhouse_boards or CATALOG_BOARDS,
            )
        if greenhouse_board is not None and greenhouse_board != self.query.greenhouse_board:
            raise ValueError("run:board_mismatch")

        started = {"title": self.query.title, "location": given}
        if self.query.greenhouse_board:
            started["greenhouse_board"] = self.query.greenhouse_board
        self.run_id = run_id or "run-" + utc_now().strftime("%Y%m%dT%H%M%S%fZ")
        created = run_id is not None or max_postings is not None  # else the folder is made on its first write
        self.files = _RunFiles(self.database, self.output, self.run_id, created=created, started=started)
        if max_postings is not None:
            private_directory(self.files.root, exist_ok=False)
        self.metered = self._bounded_ports()

    def _bounded_ports(self) -> Callable[[ModelRole], LLMPort | None]:
        """A bounded NVIDIA run records every attempt before it is sent; other runs get None here."""
        if self.max_postings is None or self.settings.llm_provider != "nvidia":
            return lambda _: None
        sink = build_trace_sink(self.settings.app_data_root)
        record = partial(sink.record_direct, required=True)
        attempts = PostingAttempts(self.run_id, self.max_postings, record)
        _, inference_lock = job_locks(self.settings.app_data_root)

        def metered_port(role: ModelRole) -> LLMPort:
            adapter = _guarded(self.settings, NvidiaLLMAdapter(self.settings, role, attempts=attempts))
            return self.counters.wrap(SerializedLLMPort(adapter, inference_lock))

        return metered_port

    def tailoring(self) -> TailoringContainer:
        with self.counters.collecting():  # the writer port built here counts toward this run
            if self.max_postings is None:
                return build_tailoring_container(self.settings, self.database)
            return build_tailoring_container(
                self.settings, self.database, document_root=self.files.root, llm_port=self.metered("MODEL_WRITER")
            )

    def _extractor(self) -> LLMJobModelExtractor:
        settings = self.settings
        _, inference_lock = job_locks(settings.app_data_root)
        shared = partial(_shared_extraction_port, settings, llm_port=None, lock=inference_lock)
        return LLMJobModelExtractor(
            self.metered("MODEL_EXTRACT") or _counted(shared(), self.counters),
            max_tokens=settings.job_extraction_max_tokens,
            context_limit=settings.llm_num_ctx,
            timeout_s=settings.llm_timeout_s,
            trace_publisher=default_trace_publisher(settings),
            model_name=_model_name(settings, "MODEL_EXTRACT"),
        )

    def _versions(self) -> VersionStamp:
        if self.settings.expected_candidate is not None:
            revision = str(self.settings.expected_candidate[1])
        else:
            found = self.candidates.get_active_candidate()
            revision = str(found[0].revision) if found else "0"
        catalog_rev = hashlib.sha256("\n".join(sorted(self.skill_names)).encode("utf-8")).hexdigest()
        return VersionStamp(JOB_MODEL_VERSION, MATCHER_VERSION, catalog_rev, revision)

    def _search(
        self, outcomes: SQLiteOutcomeStore | None, applied: Callable[[ProviderPosting], bool]
    ) -> _GreenhouseSearch:
        def handled_history() -> Mapping[str, SeenRecord]:
            """Read-only for the search filter: a bounded run still skips what was handled."""
            if outcomes is not None:
                return outcomes.latest()
            return read_latest(self.database, _applied_identity(self.jobs))

        return _GreenhouseSearch(
            self.settings, self.database, self.candidates, self.query,
            fresh=lambda found: unhandled(found, handled_history(), applied, self._versions()),
        )  # fmt: skip

    def _close(self, greenhouse: _GreenhouseSearch) -> None:
        greenhouse.close()
        if self.checkpointer is not None:
            self.checkpointer.conn.close()

    def ports(
        self,
        tailoring: TailoringContainer,
        outcomes: SQLiteOutcomeStore | None,
        *,
        form_sites: frozenset[str] | None,
        no_submit: bool,
    ) -> PipelinePorts:
        """The ports every run has; ``outcomes`` is None for a bounded run, which records nothing."""
        settings, database = self.settings, self.database
        applied = _applied_posting(self.jobs)

        greenhouse = self._search(outcomes, applied)

        record = _trace_record(settings)
        tailor = gated_tailor(
            tailoring.service,
            render_resume=render_resume_pdf,
            render_letter=render_letter_pdf,
            trace=record,
            prompt_version=TAILORING_VERSION,
        )
        # Rank the full batch, but only prepare its strongest eligible posting for a direct board.
        limit = 1 if self.query.greenhouse_board else min(settings.run_max_postings or 3, MAX_RUN_POSTINGS)
        return PipelinePorts(
            run_id=self.run_id,
            query=self.query,
            search=greenhouse.search,
            describe=greenhouse.describe,
            search_stats=greenhouse.stats,
            seen=SQLitePipelineRepository(database).seen,
            record=None,
            applied=applied,
            chunk=lambda text: chunk_jd(text, self.skill_names),
            extractor=self._extractor(),
            evidence=_candidate_evidence(self.candidates, self.skills, utc_now),
            tailor=tailor,
            trace=record,
            write=self.files.write,
            ready=_ready(self.candidates, SQLiteSkillRepository(database), confirmed=outcomes is None),
            close=partial(self._close, greenhouse),
            profile=_prescreen_profile(self.candidates, self.skills, self.skill_names, utc_now),
            cache=SQLiteJobModelCache(database),
            cache_input_digest=job_model_input_digest,
            prompt_version=_job_model_cache_namespace(settings),
            background=_candidate_background(self.candidates, utc_now),
            run_max_postings=self.max_postings or limit,
            max_postings=self.max_postings,
            form_sites=form_sites,  # S35 D3: None = no filter (the D19 cap above is unchanged)
            no_submit=outcomes is None or no_submit,
            checkpointer=None if settings.public_start else self.checkpointer,
            outcomes=outcomes,
            versions=self._versions,
            locate=self.files.locate,  # a bounded run has no earlier folders: it resolves only its own files
            run_lock=AdvisoryLock(settings.app_data_root / "run.lock"),
            dispatched_calls=self.counters,
        )

    def durable(
        self, ports: PipelinePorts, tailoring: TailoringContainer, outcomes: SQLiteOutcomeStore
    ) -> PipelinePorts:
        """What only a run that may be resumed, form-filled and recorded has."""

        def stored_pair(job_id: str) -> DocumentPair | None:
            found = tailoring.repo.latest(job_id)
            if found is None or tailoring.service.outdated(found[0]):  # end rather than use old text
                return None
            return found[0]

        resolver = None
        if not self.settings.public_start:
            resolver = build_resolve_service(self.settings, self.database, outcomes, counters=self.counters)
        return replace(
            ports,
            record=SQLitePipelineRepository(self.database).record,
            read=self.files.stored,
            stored_pair=stored_pair,
            earlier=_earlier_reader(self.database, self.output),
            resolver=resolver,
        )


def build_pipeline_ports(
    settings: AppSettings,
    *,
    title: str,
    location: str,
    run_id: str | None = None,
    form_sites: frozenset[str] | None = None,
    no_submit: bool = True,
    greenhouse_board: str | None = None,
    max_postings: int | None = None,
) -> PipelinePorts:
    """Adapters for ``run_pipeline``; nothing here touches the network until the run starts.

    ``run_id`` names an existing run to resume: its folder is reused instead of created.
    """
    _check_run_request(settings, run_id, max_postings, no_submit)
    run = _Run(
        settings, title=title, location=location, run_id=run_id,
        greenhouse_board=greenhouse_board, max_postings=max_postings,
    )  # fmt: skip
    tailoring = run.tailoring()
    outcomes = None
    if max_postings is None:
        outcomes = SQLiteOutcomeStore(
            run.database,
            applied_identity=_applied_identity(run.jobs),
            employer_of=_employer_of(run.database, run.output),
        )
    ports = run.ports(tailoring, outcomes, form_sites=form_sites, no_submit=no_submit)
    return ports if outcomes is None else run.durable(ports, tailoring, outcomes)
