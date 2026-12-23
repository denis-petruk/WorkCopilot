"""Composition root: every concrete adapter is wired here and nowhere else."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from textwrap import shorten

import pycountry

from job_automation.candidate.application.service import CandidateIntakeService, utc_now
from job_automation.candidate.domain.facts import facts_for_matching
from job_automation.candidate.domain.identity import candidate_identifiers
from job_automation.candidate.domain.models import Candidate
from job_automation.candidate.domain.work_auth import confirmed_authorizations
from job_automation.entrypoints.config import AppSettings
from job_automation.forms.application.service import CAPTCHA, LATER_PAGES, FormService
from job_automation.forms.ports import PageError, PagePort
from job_automation.infrastructure.documents.decoder import LocalDocumentDecoder
from job_automation.infrastructure.documents.pdf_writer import render_letter_pdf, render_resume_pdf
from job_automation.infrastructure.llm.form_open_writer import FormOpenWriter
from job_automation.infrastructure.llm.http_chat import NvidiaLLMAdapter
from job_automation.infrastructure.llm.job_reader import JOB_MODEL_VERSION, JobReader
from job_automation.infrastructure.llm.resume_parser import LLMResumeParser
from job_automation.infrastructure.llm.search_planner import SearchPlanner
from job_automation.infrastructure.llm.tailoring import LLMTailoringWriter
from job_automation.infrastructure.search.greenhouse import GreenhouseAdapter, Listings
from job_automation.infrastructure.storage.board_catalog import SQLiteBoardCatalog
from job_automation.infrastructure.storage.candidate_repo import SQLiteCandidateRepository
from job_automation.infrastructure.storage.document_repo import FileDocumentRepository
from job_automation.infrastructure.storage.outcome_repo import SQLiteOutcomeStore
from job_automation.infrastructure.storage.sqlite import (
    SQLiteDatabase,
    SQLiteJobModelCache,
    private_directory,
    write_private,
)
from job_automation.infrastructure.tracing.trace_sink import JsonlTraceSink
from job_automation.jobs.application.pipeline import GREENHOUSE_CANDIDATE_LIMIT, CandidateFacts, unhandled
from job_automation.jobs.domain.models import Job, ProviderPosting
from job_automation.jobs.domain.search_plan import SearchPlan
from job_automation.jobs.ports import CATALOG_BOARDS, SearchQuery
from job_automation.orchestration.run_edges import VersionStamp
from job_automation.orchestration.run_ports import Documents, Person, RunEvent, RunPorts
from job_automation.shared.egress import EgressGuard, Identifiers, loading
from job_automation.shared.errors import CandidateNotReadyError
from job_automation.shared.llm import LLMPort, ModelRole
from job_automation.shared.llm_retry import RetryingLLMPort
from job_automation.shared.llm_trace import TracePublisher, TracingLLMPort
from job_automation.skills.application.catalog_names import CatalogSkillNames
from job_automation.skills.domain.seed import build_seed_catalog
from job_automation.tailoring.application.files import document_files
from job_automation.tailoring.application.service import TailoringService
from job_automation.tailoring.domain.documents import NO_PDF, DocumentPair
from job_automation.tailoring.ports import Kind


def app_database(settings: AppSettings) -> SQLiteDatabase:
    database = SQLiteDatabase(settings.app_data_root / "application.db")
    database.apply_migrations()
    return database


# --- model ports -------------------------------------------------------------------------------------------------


def _llm_adapter(settings: AppSettings, role: ModelRole) -> LLMPort:
    return NvidiaLLMAdapter(settings, role)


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
        if found.needs_resume_review and not loading():
            raise CandidateNotReadyError("candidate:resume_review_required")  # the guard then sends nothing
        return candidate_identifiers(found)

    return load


def _guarded(settings: AppSettings, port: LLMPort) -> EgressGuard:
    """Every model port goes through this: nothing that identifies the candidate leaves in a request."""
    record = JsonlTraceSink(settings.app_data_root) if settings.trace_enabled else None
    return EgressGuard(port, _known_identifiers(settings), record=record)


def model_port(
    settings: AppSettings, role: ModelRole, *, given: LLMPort | None = None, traced_as: str | None = None,
) -> LLMPort:
    """The port of one model role: guarded, and tried once more when the service is busy.

    A ``given`` port is only guarded. ``traced_as`` names the workflow of a port whose caller writes no traces.
    """
    port: LLMPort = _guarded(settings, given or _llm_adapter(settings, role))
    if given is None:
        port = RetryingLLMPort(port)
    if traced_as is None or not settings.trace_enabled:
        return port
    sink = JsonlTraceSink(settings.app_data_root)
    return TracingLLMPort(port, sink, workflow=traced_as, role=role, model=settings.effective_model_name(role))


# --- the services ------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class IntakeContainer:
    service: CandidateIntakeService
    repo: SQLiteCandidateRepository


def resume_decoder(settings: AppSettings) -> LocalDocumentDecoder:
    return LocalDocumentDecoder(max_bytes=settings.max_resume_bytes, max_pages=settings.max_resume_pages)


def build_intake_container(settings: AppSettings, *, llm_port: LLMPort | None = None) -> IntakeContainer:
    database = app_database(settings)
    repo = SQLiteCandidateRepository(database)
    service = CandidateIntakeService(
        repository=repo,
        decoder=resume_decoder(settings),
        extractor=LLMResumeParser(
            model_port(settings, "MODEL_EXTRACT", given=llm_port),
            max_tokens=settings.llm_max_tokens, context_limit=settings.llm_num_ctx, timeout_s=settings.llm_timeout_s,
            trace_publisher=TracePublisher(JsonlTraceSink(settings.app_data_root)) if settings.trace_enabled else None,
            model_name=settings.effective_model_name("MODEL_EXTRACT"),
        ),
        skill_names=lambda: CatalogSkillNames(build_seed_catalog()),
    )  # fmt: skip
    return IntakeContainer(service, repo)


def build_form_service(settings: AppSettings, *, llm_port: LLMPort | None = None) -> FormService:
    writer = FormOpenWriter(
        model_port(settings, "MODEL_WRITER", given=llm_port, traced_as="forms"),
        light=model_port(settings, "MODEL_EXTRACT", given=llm_port, traced_as="forms"),
        writer_temperature=settings.writer_temperature,
        max_tokens=settings.llm_max_tokens,
        context_limit=settings.llm_num_ctx,
        timeout_s=settings.llm_timeout_s,
    )
    return FormService(open_writer=writer)


def build_search_planner(settings: AppSettings) -> SearchPlanner:
    port = model_port(settings, "MODEL_WRITER", traced_as="search_plan")
    return SearchPlanner(port, context_limit=settings.llm_num_ctx, timeout_s=settings.llm_timeout_s)


def _printed(pair: DocumentPair, job: Job) -> dict[str, str | bytes]:
    return document_files(pair, job, render_resume=render_resume_pdf, render_letter=render_letter_pdf, today=None)


def _unprintable(job: Job, pair: DocumentPair) -> str:
    """Why the PDFs cannot be made: a second page, or a character their fonts lack. Empty when they can."""
    try:
        _printed(pair, job)
    except ValueError as exc:
        return "too_long" if str(exc).endswith("too_long") else "not_printable"
    return ""


def build_tailoring_service(
    settings: AppSettings, database: SQLiteDatabase, *, llm_port: LLMPort | None = None,
) -> TailoringService:
    """The candidate is read-only here."""
    llm = model_port(settings, "MODEL_WRITER", given=llm_port, traced_as="tailoring")
    return TailoringService(
        port=LLMTailoringWriter(llm, context_limit=settings.llm_num_ctx, timeout_s=settings.llm_timeout_s),
        repository=FileDocumentRepository(settings.app_data_root),
        candidate=SQLiteCandidateRepository(database).get_active_candidate,
        unprintable=_unprintable,
    )  # fmt: skip


@dataclass(frozen=True)
class DocumentWriter:
    """The run's ``Writer``: the tailoring service and the PDFs of what it wrote."""

    service: TailoringService

    async def write(self, job: Job) -> Documents:
        result = await self.service.gated(job)
        printed = {} if NO_PDF & set(result.hard) else _printed(result.pair, job)
        return Documents(result.pair, printed, result.hard)

    async def rewrite(self, job: Job, pair: DocumentPair, kind: Kind) -> Documents:
        """The feedback comes from the document's flags: nothing the owner types reaches the writer."""
        flags = (pair.resume if kind == "resume" else pair.letter).flags
        feedback = "Fix these issues: " + ", ".join(flags) if flags else "Tighten the wording; keep every fact."
        again = await self.service.revise(job, kind, feedback)
        return Documents(again, _printed(again, job))


# --- what matching needs from the profile ------------------------------------------------------------------------


def candidate_facts(candidate: Candidate) -> CandidateFacts:
    """Where the owner may work, from their own answers only. Decided in code: no model reads this."""
    rights = tuple(confirmed_authorizations(candidate.application_profile))
    return CandidateFacts(
        rights,
        cleared=any("clearance" in item.name.casefold() for item in candidate.credentials),
        citizen=any(right.authorized and "citizen" in (right.authorization_type or "").casefold() for right in rights),
    )


def search_country(candidate: Candidate) -> str:
    """Where to search when no location is given. A search scope only, never a claim of work authorization."""
    location = candidate.personal_info.location
    try:
        return str(pycountry.countries.lookup(((location and location.country) or "CA").strip()).alpha_2)
    except LookupError:
        return "CA"


# --- the parts of one run ----------------------------------------------------------------------------------------


def search_query(plan: SearchPlan, location: str, candidate: Candidate, boards: str) -> SearchQuery:
    """``CC`` or ``City, Region, CC`` as typed; nothing typed means near the owner's home. Remote always counts."""
    *near, country = (part.strip() for part in location.split(","))
    home = candidate.personal_info.location
    city, region = near or ((home.city, home.region) if home and not location else (None, None))
    return SearchQuery(
        plan=plan, country_code=country.upper() or search_country(candidate), city=city, region=region,
        greenhouse_board=boards,
    )  # fmt: skip


def held_titles(candidate: Candidate) -> list[str]:
    return [position.title for employer in candidate.employment for position in employer.positions]


async def search_boards(adapter: GreenhouseAdapter, query: SearchQuery) -> tuple[ProviderPosting, ...]:
    """One bounded reading of the boards; a search that found nothing because boards failed is an error."""
    result = await adapter.search(query)
    incomplete = sorted({*result.coverage} - {"exhausted_supported_search"})
    if incomplete and not result.matched:
        raise ValueError(f"run:greenhouse_search_incomplete:{','.join(incomplete)}")
    return result.postings


def _run_folder(root: Path) -> Callable[[str, str, object], Path]:
    """Saves the files of one run under ``output/<run id>``."""
    def save(key: str, name: str, data: object) -> Path:
        private_directory(root / key)
        text = data if isinstance(data, (str, bytes)) else json.dumps(data, ensure_ascii=False, indent=2)
        write_private(root / key / name, text.encode() if isinstance(text, str) else text)
        return root / key / name

    return save


def build_outcome_store(database: SQLiteDatabase) -> SQLiteOutcomeStore:
    return SQLiteOutcomeStore(database)


@asynccontextmanager
async def open_chrome(settings: AppSettings, url: str) -> AsyncIterator[PagePort]:
    """The form in a visible Chrome window of its own profile, closed when the job is over."""
    from patchright.async_api import Error as BrowserError  # noqa: PLC0415 - only a run needs the browser

    from job_automation.infrastructure.browser.chrome_page import ChromePage  # noqa: PLC0415

    try:
        page, runtime = await ChromePage.launch(url, settings.app_data_root / "browser_profile")
    except BrowserError:
        raise PageError("browser_error", "navigate") from None  # no vendor text
    try:
        yield page
    finally:
        try:
            await page.page.context.close()
        except BrowserError:
            pass  # the owner closed the window
        await runtime.stop()


def ready_candidate(database: SQLiteDatabase) -> Candidate:
    active = SQLiteCandidateRepository(database).get_active_candidate()
    if active is None or active.intake_status != "ready" or active.needs_resume_review:
        raise CandidateNotReadyError("candidate:not_ready")
    return active


def build_job_reader(
    settings: AppSettings, database: SQLiteDatabase, candidate: Candidate, *, llm_port: LLMPort | None = None
) -> JobReader:
    return JobReader(
        model_port(settings, "MODEL_EXTRACT", given=llm_port, traced_as="job_search"),
        "\n".join(facts_for_matching(candidate, utc_now().date())), SQLiteJobModelCache(database),
        model_name=settings.effective_model_name("MODEL_EXTRACT"), context_limit=settings.llm_num_ctx,
        timeout_s=settings.llm_timeout_s,
    )  # fmt: skip


def open_run(
    settings: AppSettings, person: Person, *, plan: SearchPlan, location: str, say: Callable[[RunEvent], None],
    room: Callable[[], int], listings: Listings | None = None,
) -> RunPorts:
    """Everything one round needs. Nothing touches the network until the graph runs."""
    database = app_database(settings)
    active = ready_candidate(database)
    versions = VersionStamp(JOB_MODEL_VERSION, str(active.revision))
    query = search_query(plan, location, active, settings.greenhouse_boards or CATALOG_BOARDS)
    outcomes = build_outcome_store(database)
    adapter = GreenhouseAdapter(
        unhandled=lambda found: unhandled(found, outcomes.latest(), versions),
        page_size=GREENHOUSE_CANDIDATE_LIMIT, catalog=SQLiteBoardCatalog(database), listings=listings,
    )  # fmt: skip
    forms = build_form_service(settings)
    run_id = "run-" + utc_now().strftime("%Y%m%dT%H%M%S%fZ")
    save = _run_folder(settings.app_data_root / "output" / run_id)
    trace = JsonlTraceSink(settings.app_data_root) if settings.trace_enabled else lambda row: None

    async def fill(page: PagePort, job: Job, pair: DocumentPair, resume: str, letter: str) -> tuple[str, ...]:
        """The form filled in, and the one list of what the owner looks at before Submit."""
        answered: list[str] = []
        blank = await forms.fill(
            page, job, pair, active, resume=resume, letter=letter,
            tell=lambda asked, given: answered.append(f"{shorten(asked, 120, placeholder='…')} → {given}"),
        )  # fmt: skip
        return (*answered, *(
            item if item in (CAPTCHA, LATER_PAGES)
            else f"{shorten(item, 120, placeholder='…')} → left for you, your profile doesn’t say" for item in blank
        ))  # fmt: skip

    return RunPorts(
        run_id=run_id,
        search=lambda: search_boards(adapter, query),
        search_stats=adapter.stats,
        describe=adapter.describe,
        outcomes=outcomes,
        versions=versions,
        facts=candidate_facts(active),
        read=build_job_reader(settings, database, active).read,
        writer=DocumentWriter(build_tailoring_service(settings, database)),
        open_form=lambda url: open_chrome(settings, url),
        fill_form=fill,
        save=save,
        person=person,
        say=say,
        room=room,
        trace=trace,
        finish=lambda report: save("", "report.json", report.model_dump(mode="json")),
    )
