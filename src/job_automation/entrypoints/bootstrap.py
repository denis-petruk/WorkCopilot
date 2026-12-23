"""Composition root: every concrete adapter is wired here and nowhere else."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import AsyncIterator, Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from textwrap import shorten
from typing import Any

import pycountry

from job_automation.candidate.application.service import CandidateIntakeService, utc_now
from job_automation.candidate.domain.identity import candidate_identifiers
from job_automation.candidate.domain.models import Candidate
from job_automation.candidate.domain.work_auth import confirmed_authorizations
from job_automation.entrypoints.config import AppSettings
from job_automation.entrypoints.run_diary import RunDiary
from job_automation.forms.application.service import CAPTCHA, LATER_PAGES, FormService
from job_automation.forms.ports import PageError, PagePort
from job_automation.infrastructure.documents.decoder import LocalDocumentDecoder
from job_automation.infrastructure.documents.pdf_writer import render_letter_pdf, render_resume_pdf
from job_automation.infrastructure.llm.form_open_writer import FormOpenWriter
from job_automation.infrastructure.llm.http_chat import NvidiaLLMAdapter
from job_automation.infrastructure.llm.job_inference import (
    JOB_MODEL_VERSION,
    LLMJobModelExtractor,
    chunk_jd,
    job_model_input_digest,
)
from job_automation.infrastructure.llm.resume_parser import LLMResumeParser
from job_automation.infrastructure.llm.search_planner import SearchPlanner
from job_automation.infrastructure.llm.tailoring import LLMTailoringWriter
from job_automation.infrastructure.search.greenhouse import GreenhouseAdapter, Listings
from job_automation.infrastructure.search.location import within_reach
from job_automation.infrastructure.storage.board_catalog import SQLiteBoardCatalog
from job_automation.infrastructure.storage.candidate_repo import SQLiteCandidateRepository
from job_automation.infrastructure.storage.document_repo import FileDocumentRepository
from job_automation.infrastructure.storage.job_repo import SQLiteJobRepository
from job_automation.infrastructure.storage.outcome_repo import SQLiteOutcomeStore
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase, SQLiteJobModelCache, private_directory
from job_automation.infrastructure.tracing.trace_sink import TracingLLMPort, build_trace_publisher, build_trace_sink
from job_automation.jobs.application.pipeline import (
    GREENHOUSE_CANDIDATE_LIMIT,
    PrescreenProfile,
    posting_key,
    unhandled,
)
from job_automation.jobs.domain.models import DegreeLevel, Job, JobFingerprint, JobSourceKey, ProviderPosting
from job_automation.jobs.domain.policies import (
    MATCHER_VERSION,
    CandidateBackground,
    PostingPrint,
    Qualification,
    degree_level,
    former_fingerprints,
    identity_fingerprint,
    normalize_label,
    place_of,
    posting_print,
)
from job_automation.jobs.domain.search_plan import SearchPlan, build_search_plan
from job_automation.jobs.ports import CATALOG_BOARDS, PROFILE_TITLE, SearchQuery
from job_automation.orchestration.run_edges import VersionStamp
from job_automation.orchestration.run_ports import CandidateFacts, Documents, Person, RunEvent, RunPorts, RunReport
from job_automation.shared.egress import EgressGuard, Identifiers, loading
from job_automation.shared.errors import CandidateNotReadyError
from job_automation.shared.llm import LLMPort, ModelRole
from job_automation.shared.llm_retry import RetryingLLMPort
from job_automation.skills.application.catalog_names import CatalogSkillNames
from job_automation.skills.domain.models import SkillCatalog
from job_automation.skills.domain.resolver import (
    expand_terms,
    resolve_skill_qualification,
    skill_kin,
    total_experience_months,
)
from job_automation.skills.domain.seed import build_seed_catalog, offer_catalog
from job_automation.tailoring.application.files import document_files, writer_raw_files
from job_automation.tailoring.application.service import TailoringService
from job_automation.tailoring.domain.documents import NO_PDF, DocumentPair
from job_automation.tailoring.ports import Kind

HELD = ("confirmed_direct", "confirmed_inherited")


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
    record = build_trace_sink(settings.app_data_root) if settings.trace_enabled else None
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
    sink = build_trace_sink(settings.app_data_root)
    return TracingLLMPort(port, sink, workflow=traced_as, role=role, model=settings.effective_model_name(role))


def _extraction_options(settings: AppSettings) -> dict[str, Any]:
    return {
        "context_limit": settings.llm_num_ctx, "timeout_s": settings.llm_timeout_s,
        "trace_publisher": build_trace_publisher(settings.app_data_root) if settings.trace_enabled else None,
        "model_name": settings.effective_model_name("MODEL_EXTRACT"),
    }  # fmt: skip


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
            max_tokens=settings.llm_max_tokens, **_extraction_options(settings),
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


def search_facts(candidate: Candidate) -> tuple[list[str], list[str]]:
    """What the planner reads, and the held titles. No employer, school, name or contact is in it."""
    titles = [position.title for employer in candidate.employment for position in employer.positions]
    months = total_experience_months(candidate, reference_date=utc_now().date())
    facts = [f"Held: {title}" for title in titles]
    facts += [f"All work together: {months} months"] if months is not None else []
    facts += [f"Education: {item.program or item.credential}" for item in candidate.education]
    return [*facts, "Skills: " + ", ".join(skill.name for skill in candidate.skills)], titles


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
    catalog = build_seed_catalog()

    def expand(candidate: Candidate, terms: Sequence[str]) -> tuple[str, ...]:
        return expand_terms(catalog, terms, [skill.name for skill in candidate.skills])

    def kin(terms: Iterable[str]) -> Mapping[str, frozenset[str]]:
        return skill_kin(catalog, terms)

    return TailoringService(
        port=LLMTailoringWriter(llm, context_limit=settings.llm_num_ctx, timeout_s=settings.llm_timeout_s),
        repository=FileDocumentRepository(settings.app_data_root),
        candidate=SQLiteCandidateRepository(database).get_active_candidate,
        term_expander=expand, term_kin=kin, unprintable=_unprintable,
    )  # fmt: skip


@dataclass(frozen=True)
class DocumentWriter:
    """The run's ``Writer``: the tailoring service and the PDFs of what it wrote."""

    service: TailoringService

    async def write(self, job: Job) -> Documents:
        result = await self.service.gated(job)
        printed = {} if NO_PDF & set(result.hard) else _printed(result.pair, job)
        files = {**printed, **writer_raw_files(result.raw)}
        return Documents(result.pair, files, result.hard)

    async def rewrite(self, job: Job, pair: DocumentPair, kind: Kind) -> Documents:
        """The feedback comes from the document's flags: nothing the owner types reaches the writer."""
        flags = (pair.resume if kind == "resume" else pair.letter).flags
        feedback = "Fix these issues: " + ", ".join(flags) if flags else "Tighten the wording; keep every fact."
        again = await self.service.revise(job, kind, feedback)
        return Documents(again, _printed(again, job))


# --- what matching needs from the profile ------------------------------------------------------------------------


def _months_by_title(candidate: Candidate, today: date) -> tuple[tuple[str, int], ...]:
    alone = [
        (position.title, candidate.model_copy(
            update={"employment": [employer.model_copy(update={"positions": [position]})]}
        )) for employer in candidate.employment for position in employer.positions
    ]  # fmt: skip
    return tuple((title, total_experience_months(one, reference_date=today) or 0) for title, one in alone)


def candidate_facts(candidate: Candidate, catalog: SkillCatalog, names: Iterable[str], today: date) -> CandidateFacts:
    """Confirmed facts only: the owned skills, experience, education and where the owner may work."""
    catalog = offer_catalog(catalog)
    held = {
        normalize_label(value)
        for value in (
            *(item.credential for item in candidate.education),
            *(item.program for item in candidate.education),
            *(item.name for item in candidate.credentials),
        )
        if value
    }

    def supported(item: Qualification) -> bool:
        if item.kind in ("degree", "license"):
            return normalize_label(item.name) in held
        result = resolve_skill_qualification(candidate, catalog, item.name, reference_date=today)
        if result.status not in HELD:
            return False
        months = result.experience.min_months
        return item.minimum_years is None or (months is not None and Decimal(months) >= item.minimum_years * 12)

    education: list[tuple[DegreeLevel, bool]] = []
    for item in candidate.education:
        if (level := degree_level(item.credential or item.program or "")) is not None:
            education.append((level, item.end_date_status == "expected"))
    rights = candidate.application_profile.work_authorizations
    confirmed = confirmed_authorizations(candidate.application_profile)
    return CandidateFacts(
        skills=PrescreenProfile(
            frozenset(
                name.casefold() for name in names
                if resolve_skill_qualification(candidate, catalog, name, reference_date=today).status in HELD
            ),
            has_clearance=any("clearance" in item.name.casefold() for item in candidate.credentials),
            citizenship_confirmed=any(
                right.authorized and "citizen" in (right.authorization_type or "").casefold() for right in rights
            ),
        ),
        evidence=(supported, tuple(confirmed)),
        background=CandidateBackground(
            total_experience_months(candidate, reference_date=today), tuple(education),
            _months_by_title(candidate, today),
        ),
        countries=frozenset(fact.country_code for fact in confirmed),
    )  # fmt: skip


def search_country(candidate: Candidate) -> str:
    """Where to search when no location is given. A search scope only, never a claim of work authorization."""
    location = candidate.personal_info.location
    try:
        return str(pycountry.countries.lookup(((location and location.country) or "CA").strip()).alpha_2)
    except LookupError:
        return "CA"


# --- the parts of one run ----------------------------------------------------------------------------------------


def search_query(title: str, location: str, boards: str) -> SearchQuery:
    """``CC`` searches the country and remote jobs; ``City, Region, CC`` searches on site there."""
    parts = [part.strip() for part in location.split(",")]
    if not parts[-1] or len(parts) not in (1, 3):
        raise ValueError("run:location_required")
    onsite = len(parts) == 3
    return SearchQuery(
        query_ordinal=0, title=title.strip() or PROFILE_TITLE, country_code=parts[-1].upper(),
        city=parts[0] if onsite else None, region=parts[1] if onsite else None,
        work_mode="onsite" if onsite else "remote", providers=("greenhouse",), greenhouse_board=boards,
    )  # fmt: skip


def resume_search_plan(candidate: Candidate) -> SearchPlan:
    """The titles to look for when the owner typed none."""
    plan = build_search_plan(
        [position.title for employer in candidate.employment for position in employer.positions],
        [skill.name for skill in candidate.skills],
        total_experience_months(candidate, reference_date=utc_now().date()),
    )
    if not (plan.families or plan.own_titles):
        raise ValueError("run:title_required")
    return plan


def near_home(
    found: Sequence[ProviderPosting], candidate: Candidate, asked: str = ""
) -> tuple[ProviderPosting, ...]:
    """Without a place typed by the owner: remote jobs, and offices in the home city or region."""
    home = candidate.personal_info.location
    if asked or home is None:
        return tuple(found)
    country = search_country(candidate)
    return tuple(p for p in found if within_reach(p.facts.place or "", country, home.city, home.region))


async def search_boards(adapter: GreenhouseAdapter, query: SearchQuery) -> tuple[ProviderPosting, ...]:
    """One bounded reading of the boards; a search that found nothing because boards failed is an error."""
    result = await adapter.search(query)
    incomplete = sorted({item.status for item in result.coverage} - {"exhausted_supported_search"})
    if incomplete and not result.matched:
        raise ValueError(f"run:greenhouse_search_incomplete:{','.join(incomplete)}")
    return result.postings


def _write_private(path: Path, raw: bytes) -> None:
    """User-only (0600) atomic write; a symlink at the target path is refused."""
    if path.is_symlink():
        raise OSError("write:symlink_refused")
    fd, tmp_name = tempfile.mkstemp(prefix="." + path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(raw)
            output.flush()
            os.fsync(output.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def _run_folder(root: Path) -> Callable[[str, str, object], Path]:
    """Saves the files of one run under ``output/<run id>``."""
    def save(key: str, name: str, data: object) -> Path:
        private_directory(root / key)
        text = data if isinstance(data, (str, bytes)) else json.dumps(data, ensure_ascii=False, indent=2)
        _write_private(root / key / name, text.encode() if isinstance(text, str) else text)
        return root / key / name

    return save


def _older_print(database: SQLiteDatabase, output: Path) -> Callable[[str], PostingPrint | None]:
    """What a posting was that an older version recorded: read from the run folder it left, to recognise a repost."""
    def found(identity: str) -> PostingPrint | None:
        with database.transaction(write=False) as connection:
            rows = connection.execute(
                "SELECT run_id, artifact_dir FROM posting_outcomes WHERE posting_key = ? AND artifact_dir IS NOT NULL "
                "ORDER BY id DESC", (identity,),
            ).fetchall()  # fmt: skip
        for run, folder in rows:
            if Path(run).name != run or Path(folder).name != folder:  # a stored name never leaves the output folder
                continue
            try:
                facts = json.loads((output / run / folder / "jd.json").read_text(encoding="utf-8"))
                place = ""
                for page in sorted((output / run).glob("batch-*.json")):
                    for row in json.loads(page.read_text(encoding="utf-8")):
                        posting = ProviderPosting.model_validate_json(json.dumps(row))
                        if posting_key(posting) == identity:
                            place = place_of(posting.facts)
                return posting_print(facts["company"], facts["title"], place, facts["text"])
            except (OSError, ValueError, KeyError, TypeError):
                continue
        return None

    return found


class _AppliedBefore:
    """Applications the job table of an older version recorded as sent."""

    def __init__(self, database: SQLiteDatabase) -> None:
        self._jobs = SQLiteJobRepository(database)

    def _any(self, sources: Sequence[JobSourceKey], prints: Sequence[JobFingerprint]) -> bool:
        found = self._jobs.identity_candidates(tuple(sources), tuple(prints))
        return any(job.terminal is not None and job.terminal.status == "APPLIED" for job in found)

    def posting(self, posting: ProviderPosting) -> bool:
        fingerprint = identity_fingerprint(posting)
        prints = (fingerprint, *former_fingerprints(posting)) if fingerprint else ()
        return self._any((posting.alias.source,), prints)

    def key(self, key: str) -> bool:
        try:
            if key.startswith("{"):
                return self._any((), (JobFingerprint.model_validate_json(key),))
            provider, _, job_id = key.partition(":")
            return self._any((JobSourceKey.model_validate({"provider": provider, "provider_job_id": job_id}),), ())
        except ValueError:
            return False


def build_outcome_store(database: SQLiteDatabase) -> SQLiteOutcomeStore:
    return SQLiteOutcomeStore(database, applied_identity=_AppliedBefore(database).key)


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


def _cache_version(settings: AppSettings) -> str:
    """Job facts read with another model or other limits are not reused."""
    options = (
        settings.effective_model_name("MODEL_EXTRACT"), settings.nvidia_base_url,
        settings.llm_num_ctx, settings.job_extraction_max_tokens, settings.llm_max_tokens,
        settings.llm_temperature, settings.llm_timeout_s,
    )  # fmt: skip
    return f"canonical-jd-v1:{JOB_MODEL_VERSION}:{hashlib.sha256(json.dumps(options).encode()).hexdigest()}"


def ready_candidate(database: SQLiteDatabase) -> Candidate:
    active = SQLiteCandidateRepository(database).get_active_candidate()
    if active is None or active.intake_status != "ready" or active.needs_resume_review:
        raise CandidateNotReadyError("candidate:not_ready")
    return active


def _version_stamp(skill_names: tuple[str, ...], candidate: Candidate) -> VersionStamp:
    digest = hashlib.sha256("\n".join(sorted(skill_names)).encode()).hexdigest()
    return VersionStamp(JOB_MODEL_VERSION, MATCHER_VERSION, digest, str(candidate.revision))


def _job_extractor(settings: AppSettings) -> LLMJobModelExtractor:
    port = model_port(settings, "MODEL_EXTRACT")
    return LLMJobModelExtractor(port, max_tokens=settings.job_extraction_max_tokens, **_extraction_options(settings))


@contextmanager
def open_run(
    settings: AppSettings, person: Person, *, title: str, location: str, say: Callable[[RunEvent], None],
    room: Callable[[], int], diary: RunDiary, plan: SearchPlan | None = None,
    listings: Listings | None = None,
) -> Iterator[RunPorts]:
    """Everything one round needs. Nothing touches the network until the graph runs."""
    database = app_database(settings)
    active = ready_candidate(database)
    catalog = build_seed_catalog()
    names = tuple(name for skill in catalog.skills for name in (skill.canonical_name, *skill.aliases))
    versions = _version_stamp(names, active)
    query = search_query(title, location or search_country(active), settings.greenhouse_boards or CATALOG_BOARDS)
    outcomes, applied = build_outcome_store(database), _AppliedBefore(database).posting
    adapter = GreenhouseAdapter(
        plan=(plan or resume_search_plan(active)) if query.title == PROFILE_TITLE else None,
        unhandled=lambda found: unhandled(near_home(found, active, location), outcomes.latest(), applied, versions),
        page_size=GREENHOUSE_CANDIDATE_LIMIT, catalog=SQLiteBoardCatalog(database), listings=listings,
    )  # fmt: skip
    forms = build_form_service(settings)
    run_id = "run-" + utc_now().strftime("%Y%m%dT%H%M%S%fZ")
    output = settings.app_data_root / "output"
    save = _run_folder(output / run_id)
    trace = build_trace_sink(settings.app_data_root) if settings.trace_enabled else lambda row: None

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

    def finish(report: RunReport) -> None:
        save("", "report.json", report.model_dump(mode="json"))
        diary.record_run(report)

    try:
        yield RunPorts(
            run_id=run_id,
            search=lambda: search_boards(adapter, query),
            search_stats=adapter.stats,
            describe=adapter.describe,
            applied=applied,
            outcomes=outcomes,
            older_print=_older_print(database, output),
            versions=lambda: versions,
            facts=lambda: candidate_facts(active, catalog, names, utc_now().date()),
            chunk=lambda text: chunk_jd(text, names),
            extractor=_job_extractor(settings),
            cache=SQLiteJobModelCache(database),
            cache_key=job_model_input_digest,
            cache_version=_cache_version(settings),
            writer=DocumentWriter(build_tailoring_service(settings, database)),
            open_form=lambda url: open_chrome(settings, url),
            fill_form=fill,
            save=save,
            person=person,
            say=say,
            room=room,
            trace=trace,
            finish=finish,
            on_failure=diary.collect,
        )
    finally:
        adapter.close()
