"""Run local job search, preferences and preparation through safe metadata output."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import os
import re
import stat
import sys
import warnings
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any, Final, Literal, NoReturn, TypeVar, cast
from urllib.parse import urlsplit

import docx
from pydantic import BaseModel, ValidationError

from job_automation import intake_cli
from job_automation.bootstrap import (
    FormsContainer,
    JobSearchContainer,
    TailoringContainer,
    build_forms_container,
    build_intake_container,
    build_job_search_container,
    build_pipeline_ports,
    build_resolve_service,
    build_run_form_stage,
    build_tailoring_container,
    document_files,
)
from job_automation.candidate.intake_contracts import ConfirmReadyCommand
from job_automation.config import AppSettings
from job_automation.forms.page import PagePort
from job_automation.forms.service import FormError
from job_automation.infrastructure.credentials import KeyringStore
from job_automation.jobs.contracts import (
    BoardSearchResult,
    JobSearchPort,
    JobSearchResultEntry,
    ListJobResults,
    RunJobSearch,
    SearchQuery,
)
from job_automation.jobs.models import Job, JobPreferencesPayload, SearchScope, SearchTarget
from job_automation.jobs.pipeline import FormOutcome, FormStatus, PipelinePorts, run_pipeline
from job_automation.resolve.service import Parked, PoolJob, Question, Report, ResolveService
from job_automation.shared.errors import ArtifactSizeLimitError, CandidateNotReadyError, DomainError
from job_automation.shared.llm import LLMPort, ModelRole
from job_automation.shared.llm_counting import CountingLLMPort
from job_automation.tailoring.documents import DocumentPair
from job_automation.tailoring.service import Decision

_Command = TypeVar("_Command", bound=BaseModel)
_INPUT_LIMIT = 1_048_576
ROLES: tuple[ModelRole, ModelRole, ModelRole] = ("MODEL_EXTRACT", "MODEL_WRITER", "MODEL_FORM")


@dataclass(frozen=True)
class CliPorts:
    """Injected ports; ``main`` uses them instead of live adapters."""

    llm: Mapping[ModelRole, LLMPort]
    search: JobSearchPort | None = None

    def __post_init__(self) -> None:
        if missing := [role for role in ROLES if role not in self.llm]:
            raise MissingRolesError(f"ports:missing_roles:{','.join(missing)}")


class MissingRolesError(DomainError):
    """Injected ports lack a model role."""


class NoPreferencesError(DomainError):
    """No saved search matches."""


class AmbiguousPreferencesError(DomainError):
    """Several saved searches match and none was chosen."""


class _PrivateInputParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        # argparse can embed rejected values in its error text.
        self.print_usage(sys.stderr)
        self.exit(2, "search: invalid_arguments\n")


def _revision(raw: str) -> int:
    value = int(raw)
    if value < 1:
        raise argparse.ArgumentTypeError("expected a positive revision")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = _PrivateInputParser(
        prog="python -m job_automation.job_search_cli",
        description="Manage saved job searches and prepare eligible vacancies.",
        allow_abbrev=False,
    )
    actions = parser.add_subparsers(dest="action", required=True)
    for action in ("preferences-create", "preferences-replace"):
        entry = actions.add_parser(action, allow_abbrev=False)
        source = entry.add_mutually_exclusive_group(required=True)
        source.add_argument("--input-file", type=Path, help="Read a private local JSON file.")
        source.add_argument("--json-stdin", action="store_true", help="Read JSON from stdin.")
        source.add_argument("--prompt", action="store_true", help="Enter JSON with terminal echo disabled.")
        if action == "preferences-replace":
            entry.add_argument("--preferences-id", required=True)
            entry.add_argument("--expected-revision", type=_revision, required=True)
    for action in ("preferences-show", "results"):
        entry = actions.add_parser(action, allow_abbrev=False)
        entry.add_argument("--preferences-id", required=True)
    actions.add_parser("preferences-list", allow_abbrev=False)
    actions.add_parser("profile", allow_abbrev=False, help="Enter or update your facts (intake form).")
    actions.add_parser("gaps", allow_abbrev=False, help="Fill the missing intake facts.")
    search = actions.add_parser("search", allow_abbrev=False)
    search.add_argument("--preferences-id", required=True)
    search.add_argument("--expected-revision", type=_revision, required=True)
    resume = actions.add_parser("resume-search", allow_abbrev=False)
    resume.add_argument("--preferences-id", required=True)
    resume.add_argument("--expected-revision", type=_revision, required=True)
    resume.add_argument("--run-id", required=True)
    review = actions.add_parser("document-review", allow_abbrev=False, help="Show or set the persisted review setting.")
    review.add_argument("--set", choices=("on", "off"), default=None)
    final = actions.add_parser("final-review", allow_abbrev=False, help="Show or set the final submission review.")
    final.add_argument("--set", choices=("on", "off"), default=None)
    run = actions.add_parser("run", allow_abbrev=False, help="Search, apply one posting at a time, resolve, report.")
    run.add_argument("--title", default="")
    run.add_argument("--location", default="", help="CC (remote) or 'City, Region, CC' (onsite and remote).")
    run.add_argument("--max-postings", type=_revision, default=None)
    run.add_argument("--ats", default="", help="Comma-separated hosts to apply on, e.g. greenhouse,lever,ashby.")
    run.add_argument("--apply", action="store_true", help=argparse.SUPPRESS)
    run.add_argument("--no-form", action="store_true", help="Stop after the tailored files; do not open the form.")
    extract = actions.add_parser("extract", allow_abbrev=False, help="Ingest a résumé and confirm the profile.")
    extract.add_argument("--resume-file", type=Path, required=True)
    extract.add_argument("--yes", action="store_true", help="Confirm the profile without asking.")
    tailor = actions.add_parser("tailor", allow_abbrev=False, help="Draft documents for ready postings.")
    tailor.add_argument("--preferences-id", default="")
    tailor.add_argument("--max-postings", type=_revision, default=None)
    return parser


class ReviewCancelled(DomainError):
    """The operator ended a review without an answer (end of input); nothing is submitted."""

    def __init__(self) -> None:
        super().__init__("review:cancelled")


def _ask(prompt: str) -> str:
    try:
        return input(prompt)
    except EOFError:
        raise ReviewCancelled from None


FLAG_HINTS: Final[Mapping[str, str]] = {
    "unsupported_number": "a number is not in your profile or the stored facts",
    "unsupported_tech": "a tool or technology is not in your profile or the stored facts",
    "status_mismatch": "a credential is described with a status that differs from your profile",
    "letter_shape": "the cover letter is missing four paragraphs or the company name in the opening and closing",
    "bullet_dropped": (
        "a resume bullet was dropped because it cited no valid fact or added an unsupported tool or number"
    ),
    "position_fallback": "a position used its top profile fact instead of a written bullet",
    "unsupported_employer": "an employer named in the document is not in your profile",
    "resume_over_one_page": "the résumé does not fit on one page",
    "letter_length": "the cover letter is outside the expected length",
    "banned_phrase": "the document uses a phrase on the banned list",
}


def review_warnings(pair: DocumentPair) -> tuple[str, ...]:
    """One display line per flag on either document; flags never block approval."""
    lines: list[str] = []
    for label, document in (("resume", pair.resume), ("letter", pair.letter)):
        for code in document.flags:
            hint = FLAG_HINTS.get(code)
            lines.append(f"  ! {label}: {code} - {hint}" if hint else f"  ! {label}: {code}")
    return tuple(lines)


async def _terminal_review(pair: DocumentPair) -> Decision:
    """Show both documents and pause the run until the operator decides."""
    print(f"\n=== RESUME (r{pair.resume.revision}) flags={list(pair.resume.flags)} ===\n{pair.resume.text}")
    print(f"\n=== LETTER (r{pair.letter.revision}) flags={list(pair.letter.flags)} ===\n{pair.letter.text}\n")
    warnings = review_warnings(pair)
    for line in warnings:
        print(line)
    if warnings:
        print()
    while True:
        choice = _ask("[a]pprove, change [r]esume, change [l]etter: ").strip().lower()[:1]
        if choice == "a":
            return Decision("approve")
        if choice in ("r", "l"):
            return Decision("revise", "resume" if choice == "r" else "letter", _ask("What should change? ").strip())


async def _terminal_pause(reason: str, *, user: str) -> bool:
    """Freeze the whole run for the human. Mailbox authorization stores an app password in the Keychain."""
    if reason == "MAIL_AUTHORIZATION":
        if not user:
            print("mail:user_missing", file=sys.stderr)
            return False
        secret = getpass.getpass(f"First-time mailbox access: app password for {user} (blank to cancel): ")
        if secret:
            KeyringStore().set(f"job-automation:mail:{user}", secret)
        return bool(secret)
    prompt = "Complete the verification in the open window, then press Enter (q to give up): "
    try:
        answer = await asyncio.wait_for(asyncio.to_thread(input, prompt), timeout=900)
    except TimeoutError:
        return False
    return answer.strip().lower() != "q"


async def _terminal_final_review(rows: tuple[tuple[str, str], ...]) -> Literal["submit", "changes"]:
    print("\n=== FINAL REVIEW ===\n" + "\n".join(f"{label}: {value}" for label, value in rows))
    while True:
        choice = _ask("[y]es submit, [c]hange (edit the open page, then it is re-checked): ").strip().lower()[:1]
        if choice in ("y", "c"):
            return "submit" if choice == "y" else "changes"


def _resume_file(root: Path, job_id: str, text: str) -> str:
    """The approved résumé text as a .docx the browser can upload."""
    path = root / "documents" / job_id / "resume.docx"
    path.parent.mkdir(parents=True, exist_ok=True)
    document = docx.Document()
    for line in text.splitlines():
        document.add_paragraph(line.lstrip("# "))
    document.save(str(path))
    return str(path)


@asynccontextmanager
async def _browser(
    settings: AppSettings, job: Job, resume_text: str, *, resume_pdf: Path | None = None
) -> AsyncIterator[tuple[PagePort, str]]:
    """The job's page in a persistent browser profile plus its résumé file (the given PDF, else a .docx)."""
    from job_automation.infrastructure.browser.chrome_page import ChromePage  # noqa: PLC0415

    page, runtime = await ChromePage.launch(job.apply_page, settings.app_data_root / "browser_profile")
    try:
        yield page, str(resume_pdf) if resume_pdf else _resume_file(settings.app_data_root, job.job_id, resume_text)
    finally:
        await page.page.context.close()
        await runtime.stop()


def _terminal_select(parked: Sequence[Parked]) -> set[str]:
    for number, item in enumerate(parked, 1):
        print(f"{number}. {item.job.posting.title} at {item.job.posting.company}: {', '.join(item.questions)}")
    raw = input("Finish which? (numbers, 'all', blank for none): ").strip().lower() if parked else ""
    picked = {int(n) for n in raw.replace(" ", "").split(",") if n.isdigit()}
    return {p.job.job_id for i, p in enumerate(parked, 1) if raw == "all" or i in picked}


def _terminal_ask(question: Question) -> str:
    return input(f"[{question.scope}] {question.label} ")


def _resolve_inputs(
    results: ListJobResults, forms: FormsContainer, documents: TailoringContainer
) -> tuple[list[Parked], list[PoolJob], list[str]]:
    """Parked postings with their saved documents, plus applied jobs and close matches as the recommendation pool."""
    jobs = {job.job_id: job for job in results.prepared}
    parked: list[Parked] = []
    pool: list[PoolJob] = []
    countries: list[str] = []
    for entry in results.ready:
        job, record = jobs.get(entry.job_id), forms.repo.parked(entry.job_id)
        stored = documents.repo.latest(entry.job_id)
        if job is None:
            continue
        if record is not None and stored is not None:
            parked.append(Parked(job, stored[0], tuple(record.get("questions", ())), entry.gaps))
        elif entry.route == "close" or forms.repo.attempt(entry.job_id) == "applied":
            pool.append(PoolJob(entry.job_id, job.posting.title, entry.gaps))
        if entry.route in ("close", "park") and entry.eligibility == "unknown" and job.requirements is not None:
            countries += [a.country_code for a in job.requirements.requirements.administrative if a.country_code]
    return parked, pool, countries


async def _resolve(
    settings: AppSettings, service: ResolveService, inputs: tuple[list[Parked], list[PoolJob], list[str]], *,
    ask: Callable[[Question], str] = _terminal_ask, open_page: Any = _browser,
) -> Report:  # fmt: skip
    @asynccontextmanager
    async def session(item: Parked) -> AsyncIterator[tuple[PagePort, str]]:
        async with open_page(settings, item.job, item.pair.resume.text) as opened:
            yield opened

    parked, pool, countries = inputs
    return await service.run(
        parked, select=_terminal_select, ask=ask, session=session, pool=pool, close_countries=countries
    )


def _setup_ask(question: Question) -> str:
    """Work-authorization setup; for Canada, Enter confirms authorized and no sponsorship. Only y/n is a fact.

    End of input raises ``EOFError`` so nothing is written: an empty answer would be saved as "not authorized".
    """
    default = ("n" if "sponsorship" in question.label else "y") if "Canada" in question.label else ""
    while True:
        answer = input(f"[{question.scope}] {question.label} " + (f"[{default}] " if default else ""))
        answer = answer.strip().lower()[:1] or default
        if answer in ("y", "n"):
            return answer


def run_payload(title: str, location: str) -> JobPreferencesPayload:
    parts = [part.strip() for part in location.split(",")]
    scopes = [SearchScope(country_code=parts[-1].upper(), work_mode="remote")]
    if len(parts) == 3:
        scopes.insert(0, SearchScope(country_code=parts[2].upper(), work_mode="onsite", region=parts[1], city=parts[0]))
    return JobPreferencesPayload(schema_version=1, targets=(SearchTarget(title=title),), scopes=tuple(scopes))


def _safe_url(url: str) -> str:
    """Drop query, fragment and userinfo; drop the URL itself when it cannot be parsed."""
    try:
        parts = urlsplit(url)
        return parts._replace(netloc=parts.netloc.rpartition("@")[2], query="", fragment="").geturl()
    except ValueError:
        return ""


async def _apply_one(
    settings: AppSettings, job: Job, *, forms: FormsContainer, documents: TailoringContainer, open_page: Any,
    files: Callable[[DocumentPair], tuple[Path, str]] | None = None,
) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
    """Review the tailored pair, open the page, fill and submit behind the gate: (status, reasons, details).

    ``files`` turns the approved pair into the PDF paths to upload (résumé path, letter path).
    """
    from patchright.async_api import Error as BrowserError  # noqa: PLC0415

    try:
        deliveries = await documents.service.deliver(
            [(job, "advance")], _terminal_review, lambda p: print(_handoff_line(p))
        )
        for delivery in deliveries:  # one posting in, at most one delivery out; only an approved pair goes on
            if delivery.status != "handed_off":
                return delivery.status, (), ()
            resume_pdf, letter = files(delivery.pair) if files else (None, None)
            extra = {} if resume_pdf is None else {"resume_pdf": resume_pdf}
            async with open_page(settings, job, delivery.pair.resume.text, **extra) as (page, path):
                done = await forms.service.apply(job, delivery.pair, page, path, letter)
            return done.status, done.reasons, done.details
    except ReviewCancelled:
        return "cancelled", (), ()
    except BrowserError as exc:
        first = next((line.strip() for line in str(exc).splitlines() if line.strip()), "")
        clean = re.sub(r"https?://\S+", lambda m: _safe_url(m.group(0)), first)
        suffix = f": {clean[:160]}" if clean else ""
        raise FormError(f"form:browser:{type(exc).__name__}{suffix}") from exc
    return "held", (), ()


def _form_status(status: str) -> FormStatus:
    """The three outcomes the run report keeps; every other status is parked for the human."""
    return status if status in ("applied", "parked", "cancelled") else "parked"  # type: ignore[return-value]


def _pipeline_form(
    settings: AppSettings, ports: PipelinePorts, *, forms: FormsContainer, documents: TailoringContainer,
    open_page: Any = _browser,
) -> Callable[[Job, str], Awaitable[FormOutcome]]:
    """The ``run`` form stage: the same review, fill and gate as ``--apply``, on the files the run just wrote."""

    async def form(job: Job, key: str) -> FormOutcome:
        folder = settings.app_data_root / "output" / ports.run_id / key

        def files(pair: DocumentPair) -> tuple[Path, str]:
            made = document_files(pair, company=job.posting.company, role=job.posting.title)
            for name, data in made.items():  # a revised pair replaces the first draft on disk
                ports.write(key, name, data)
            return folder / "resume.pdf", str(folder / "letter.pdf")

        status, reasons, _ = await _apply_one(
            settings, job, forms=forms, documents=documents, open_page=open_page, files=files
        )
        kind = _form_status(status)
        return FormOutcome(kind, reasons if kind == status else (status, *reasons))

    return form


async def _run(
    args: argparse.Namespace, settings: AppSettings, *, ports: dict[ModelRole, LLMPort],
    search_port: JobSearchPort | None = None, open_page: Any = _browser,
) -> dict[str, object]:  # fmt: skip
    """Setup, search, each ready posting in queue order to its outcome, resolution, resumed parks, report. 0 calls."""
    extract, writer, form = (CountingLLMPort(ports[role]) for role in ROLES)
    limit = args.max_postings or settings.run_max_postings
    box = build_job_search_container(settings, llm_port=extract, search_port=search_port,
                                     should_end=lambda: limit is not None and box.service.cached_count() >= limit)
    try:
        service, db = box.service, box.db
        pause = partial(_terminal_pause, user=settings.mail_user)
        forms = build_forms_container(settings, db, pause=pause, review=_terminal_final_review, llm_port=form)
        documents = build_tailoring_container(settings, db, llm_port=writer)
        resolve = build_resolve_service(settings, db, forms, llm_port=writer)
        if notice := forms.gate.notice():
            print(notice, file=sys.stderr)
        title, location = args.title or settings.run_title, args.location or settings.run_location
        payload = run_payload(title, location) if title and location else None
        saved = [p for p in service.list_preferences() if payload in (None, p.payload)]
        if payload is None and len(saved) != 1:
            raise ValueError("run:preferences_ambiguous")  # no flags: exactly one saved search is used
        prefs = saved[-1] if saved else service.create_preferences(cast(JobPreferencesPayload, payload))
        countries = sorted({scope.country_code for scope in prefs.payload.scopes})
        await _resolve(settings, resolve, ([], [], countries), ask=_setup_ask)
        await service.search_jobs(prefs.preferences_id, prefs.revision)
        results = service.list_results(prefs.preferences_id)
        jobs, rows = {job.job_id: job for job in results.prepared}, dict[str, dict[str, Any]]()

        async def handle(entry: JobSearchResultEntry) -> None:
            job, row, before = jobs[entry.job_id], rows[entry.job_id], (writer.dispatched_calls, form.dispatched_calls)
            host = urlsplit(job.apply_page).hostname or ""
            row.update(outcome={"park": "parked", "advance": "held"}.get(str(entry.route), entry.route), reasons=[])
            if entry.route == "advance" and args.ats and not any(t and t in host for t in args.ats.split(",")):
                row["outcome"] = "ats_filtered"
            elif entry.route == "advance":
                status, reasons, details = await _apply_one(
                    settings, job, forms=forms, documents=documents, open_page=open_page
                )
                row.update(outcome=status, reasons=list(reasons), details=list(details))
            row["calls"]["tailoring"] += writer.dispatched_calls - before[0]
            row["calls"]["form"] += form.dispatched_calls - before[1]

        for entry in [e for e in results.ready if e.job_id in jobs][:limit]:
            job = jobs[entry.job_id]
            rows[job.job_id] = {"job_id": job.job_id, "title": job.posting.title, "company": job.posting.company,
                                "score": entry.score, "calls": {"extraction": int(entry.cache == "fresh"),
                                                                "tailoring": 0, "form": 0}}  # fmt: skip
            await handle(entry)
        before = writer.dispatched_calls
        inputs = _resolve_inputs(service.list_results(prefs.preferences_id), forms, documents)
        report = await _resolve(settings, resolve, inputs, open_page=open_page)
        for j in rows.keys() & {*report.applied, *report.skipped}:  # form parks finished here: never run again
            rows[j].update(outcome=("applied", "skipped")[j in report.skipped], reasons=[*report.skipped.get(j, ())],
                           details=[*report.details.get(j, ())])
        for entry in service.list_results(prefs.preferences_id).ready:  # answered parks re-route, same score, 0 calls
            if rows.get(entry.job_id, {}).get("outcome") == "parked":
                await handle(entry)
        unresolved = [{"job_id": e.job_id, "outcome": "unresolved", "reasons": [e.reason]} for e in results.unresolved]
        totals = {k: c.dispatched_calls for k, c in (("extraction", extract), ("writer", writer), ("form", form))}
        return {"postings": [*rows.values(), *unresolved], "resolution_applied": list(report.applied),
                "resolution_skipped": {k: list(v) for k, v in report.skipped.items()},
                "resolution_details": {k: list(v) for k, v in report.details.items() if v},
                "recommendations": [asdict(r) for r in report.recommendations], "calls": {
                    **totals, "recommendations": writer.dispatched_calls - before, "total": sum(totals.values())}}
    finally:
        box.close()


def _run_apply(args: argparse.Namespace, settings: AppSettings, ports: CliPorts | None) -> int:
    """Form stage: ``_run`` on injected ports; writes the report under the data root and prints its path."""
    if ports is None or ports.search is None:
        print("run:apply_needs_ports", file=sys.stderr)
        return 2
    report = asyncio.run(_run(args, settings, ports=dict(ports.llm), search_port=ports.search))
    out = settings.app_data_root / "output"
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"apply-{datetime.now(UTC):%Y%m%dT%H%M%S%fZ}.json"
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as sink:
        sink.write(json.dumps(report, default=str))
    print(json.dumps({"report": str(path)}))
    return 0


def _read_file(path: Path, limit: int) -> bytes:
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
    with os.fdopen(os.open(path, flags), "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise OSError("search:invalid_source_file")
        data = source.read(limit + 1)
    if len(data) > limit:
        raise ArtifactSizeLimitError("search:input_byte_limit")
    return data


def _read_command(args: argparse.Namespace, model: type[_Command]) -> _Command:
    path: Path | None = args.input_file
    if path is not None:
        data: str | bytes = _read_file(path, _INPUT_LIMIT)
    elif args.prompt:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            data = getpass.getpass("JSON: ")
        if len(data.encode("utf-8")) > _INPUT_LIMIT:
            raise ArtifactSizeLimitError("search:input_byte_limit")
    else:
        data = sys.stdin.buffer.read(_INPUT_LIMIT + 1)
        if len(data) > _INPUT_LIMIT:
            raise ArtifactSizeLimitError("search:input_byte_limit")
    return model.model_validate_json(data)


def _results_payload(results: ListJobResults) -> dict[str, object]:
    prepared = {job.job_id: job for job in results.prepared}

    def entries(items: tuple[JobSearchResultEntry, ...]) -> list[dict[str, object]]:
        output: list[dict[str, object]] = []
        for entry in items:
            row: dict[str, object] = {
                "job_id": entry.job_id,
                "queue_position": entry.queue_position,
                "job_revision": entry.job_revision,
                "reason": entry.reason,
                "cache": entry.cache,
                "score": entry.score,
                "gaps": list(entry.gaps),
                "eligibility": entry.eligibility,
                "route": entry.route,
            }
            job = prepared.get(entry.job_id)
            if job is not None:
                posting = job.posting
                key = job.fingerprint.company if job.fingerprint and job.fingerprint.title == "apply-key" else None
                source = job.canonical_source
                row.update(
                    {
                        "identity": {"source": f"{source.provider}:{source.provider_job_id}", "apply_key": key},
                        "title": posting.title,
                        "company": posting.company,
                        "work_mode": posting.work_mode,
                        "posted_on": posting.posted_on.isoformat() if posting.posted_on else None,
                    }
                )
            output.append(row)
        return output

    return {
        "preferences_id": results.preferences_id,
        "preferences_revision": results.preferences_revision,
        "run_id": results.run_id,
        "phase": results.phase,
        "coverage": [item.model_dump(mode="json") for item in results.coverage],
        "expansion": [item.model_dump(mode="json") for item in results.expansion],
        "counts": {
            "ready": len(results.ready),
            "pending": len(results.pending),
            "unresolved": len(results.unresolved),
        },
        "ready": entries(results.ready),
        "pending": entries(results.pending),
        "unresolved": entries(results.unresolved),
    }


def _handoff_line(pair: DocumentPair) -> str:
    """The document references the form stage receives: job, revision and hash per document, never the text."""
    docs = (("resume", pair.resume), ("letter", pair.letter))
    refs = {kind: {"revision": doc.revision, "sha256": doc.sha256} for kind, doc in docs}
    return "HANDOFF " + json.dumps({"job_id": pair.job_id, **refs})


def _extract(
    args: argparse.Namespace, settings: AppSettings, *, llm_port: LLMPort | None, confirm: Callable[[str], str] = input,
) -> int:
    """Ingest a résumé, show the draft, then confirm it ready once upfront facts are reviewed (asks unless --yes)."""
    try:
        raw = intake_cli.read_file(args.resume_file, settings.max_resume_bytes, private=False)
    except OSError:
        print("extract: invalid_input", file=sys.stderr)
        return 1
    service = build_intake_container(settings, llm_port=llm_port).service
    asyncio.run(service.ingest_and_extract_resume(raw_bytes=raw, filename=args.resume_file.name))
    intake_cli._show_state(service.get_active_state())
    if not args.yes and confirm("Save profile? [y/N]: ").strip().lower() not in ("y", "yes"):
        print("extract: not_saved", file=sys.stderr)
        return 0
    state = service.get_active_state()
    candidate, review = state if state is not None else (None, None)
    if candidate is None or review is None:
        raise CandidateNotReadyError("candidate:review_missing")
    if not review.upfront_facts_reviewed:  # never confirmed from model output: the owner supplies them
        print("extract: upfront_facts_pending (run profile, then confirm)", file=sys.stderr)
        return 0
    service.confirm_candidate_ready(
        ConfirmReadyCommand(candidate_id=candidate.candidate_id, expected_revision=candidate.revision),
    )
    intake_cli._show_state(service.get_active_state())
    return 0


class _NoSearch:
    """``tailor`` reads saved results only; a search here would be a bug, and no JobSpy adapter is built."""

    async def search(self, query: SearchQuery) -> BoardSearchResult:
        raise RuntimeError("tailor:search_unused")


def _tailor(args: argparse.Namespace, settings: AppSettings, *, llm_port: LLMPort | None) -> int:
    """Tailor documents for the ready advance postings of one saved search; prints a handoff line per pair."""
    container = build_job_search_container(settings, search_port=_NoSearch())
    try:
        documents = build_tailoring_container(settings, container.db, llm_port=llm_port)
        saved = container.service.list_preferences()
        ids = [p.preferences_id for p in saved if args.preferences_id in ("", p.preferences_id)]
        if not ids:
            raise NoPreferencesError("tailor:no_preferences")
        if len(ids) > 1:
            raise AmbiguousPreferencesError("tailor:preferences_ambiguous")
        results = container.service.list_results(ids[0])
        jobs = {job.job_id: job for job in results.prepared}
        items = [(jobs[e.job_id], e.route) for e in results.ready if e.route == "advance" and e.job_id in jobs]
        items = items[: args.max_postings or settings.run_max_postings]
        done = asyncio.run(documents.service.deliver(items, _terminal_review, lambda p: print(_handoff_line(p))))
        print(f"handed off: {sum(d.status == 'handed_off' for d in done)} of {len(done)} tailored")
        return 0
    finally:
        container.close()


def main(argv: Sequence[str] | None = None, *, ports: CliPorts | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.action in ("profile", "gaps"):
        return intake_cli.main(["upfront"] if args.action == "profile" else ["gaps"])
    container: JobSearchContainer | None = None
    try:
        settings = AppSettings()
        if args.action == "run" and args.apply:
            return _run_apply(args, settings, ports)
        if args.action == "run" and ports is not None:
            print("run:offline_needs_apply", file=sys.stderr)
            return 2
        if args.action == "extract":
            return _extract(args, settings, llm_port=None if ports is None else ports.llm["MODEL_EXTRACT"])
        if args.action == "tailor":
            return _tailor(args, settings, llm_port=None if ports is None else ports.llm["MODEL_WRITER"])
        if args.action == "run":  # bounded pipeline: tailor, then the form stage unless --no-form
            pipeline = build_pipeline_ports(settings, title=args.title, location=args.location)
            if not args.no_form:
                pause = partial(_terminal_pause, user=settings.mail_user)
                forms, documents = build_run_form_stage(settings, pause=pause, review=_terminal_final_review)
                pipeline = replace(pipeline, form=_pipeline_form(settings, pipeline, forms=forms, documents=documents))
            limit, backoff = settings.jobspy_max_requests, settings.jobspy_backoff_seconds
            report = asyncio.run(run_pipeline(pipeline, max_requests=limit, backoff=backoff))
            path = settings.app_data_root / "output" / report.run_id / "report.json"
            print(json.dumps({"report": str(path), "stopped": report.stopped, "next_step": report.next_step}))
            return 1 if report.stopped == "error" else 0
        if ports is None:
            container = build_job_search_container(settings)
        else:
            container = build_job_search_container(
                settings, llm_port=ports.llm["MODEL_EXTRACT"], search_port=ports.search
            )
        service = container.service
        if args.action == "preferences-create":
            preferences = service.create_preferences(_read_command(args, JobPreferencesPayload))
            print(json.dumps({"preferences_id": preferences.preferences_id, "revision": preferences.revision}))
            return 0
        if args.action == "preferences-replace":
            preferences = service.replace_preferences(
                args.preferences_id,
                args.expected_revision,
                _read_command(args, JobPreferencesPayload),
            )
            print(json.dumps({"preferences_id": preferences.preferences_id, "revision": preferences.revision}))
            return 0
        if args.action == "preferences-show":
            preferences = service.show_preferences(args.preferences_id)
            print(
                json.dumps(
                    {
                        "preferences_id": preferences.preferences_id,
                        "revision": preferences.revision,
                        "payload": preferences.payload.model_dump(mode="json"),
                    }
                )
            )
            return 0
        if args.action == "preferences-list":
            print(
                json.dumps(
                    {
                        "preferences": [
                            {
                                "preferences_id": item.preferences_id,
                                "revision": item.revision,
                                "title_count": len(item.payload.targets),
                                "scope_count": len(item.payload.scopes),
                            }
                            for item in service.list_preferences()
                        ]
                    }
                )
            )
            return 0
        if args.action == "search":
            outcome: RunJobSearch = asyncio.run(
                service.search_jobs(args.preferences_id, args.expected_revision)
            )
            print(outcome.model_dump_json())
            return 0
        if args.action == "resume-search":
            outcome = asyncio.run(
                service.resume_search(args.preferences_id, args.expected_revision, args.run_id)
            )
            print(outcome.model_dump_json())
            return 0
        if args.action == "final-review":
            pause = partial(_terminal_pause, user=settings.mail_user)
            forms = build_forms_container(settings, container.db, pause=pause, review=_terminal_final_review)
            gate = forms.gate
            if args.set is not None:
                print(gate.set_review(args.set == "on"))
            print(json.dumps({"final_review": gate.reviewing()}))
            return 0
        if args.action == "document-review":
            documents = build_tailoring_container(settings, container.db)
            if args.set is not None:
                documents.repo.set_document_review(args.set == "on")
            print(json.dumps({"document_review": documents.repo.document_review()}))
            return 0
        print(json.dumps(_results_payload(service.list_results(args.preferences_id))))
        return 0
    except DomainError as error:
        print(f"search: {type(error).__name__}", file=sys.stderr)
        return 1
    except (EOFError, getpass.GetPassWarning, OSError, ValidationError, ValueError):
        print("search: invalid_input", file=sys.stderr)
        return 1
    finally:
        if container is not None:
            container.close()


if __name__ == "__main__":
    from job_automation.config import load_env_files

    load_env_files()
    raise SystemExit(main())
