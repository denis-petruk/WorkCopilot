"""Run local job search, preferences and preparation through safe metadata output."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import os
import stat
import sys
import warnings
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import AbstractContextManager, asynccontextmanager, nullcontext
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import Any, Final, Literal, TypeVar

import docx
from pydantic import BaseModel, ValidationError

from job_automation.candidate.domain.intake import ConfirmReadyCommand
from job_automation.entrypoints import _intake
from job_automation.entrypoints._prompts import OwnerPrompts
from job_automation.entrypoints._run_driver import (
    BrowserRunSession,
    PairBox,
    TerminalInterruptHandler,
    track_pairs,
    track_revisions,
)
from job_automation.entrypoints.bootstrap import (
    INDEED_REMOVED,
    FormsContainer,
    JobSearchContainer,
    RunCounters,
    TailoringContainer,
    build_intake_container,
    build_job_search_container,
    build_pipeline_ports,
    build_run_form_stage,
    build_tailoring_container,
    document_run_query,
    open_run_state,
    owner_revise,
)
from job_automation.entrypoints.config import AppSettings
from job_automation.entrypoints.run_diary import Did, RunDiary, build_run_diary, did_from_run_args
from job_automation.forms.application.service import FormError
from job_automation.forms.ports import PagePort
from job_automation.infrastructure.documents.pdf_writer import render_letter_pdf, render_resume_pdf
from job_automation.infrastructure.secrets.credentials import KeyringStore
from job_automation.jobs.application.pipeline import (
    PipelinePorts,
    RunReport,
    resume_pipeline,
    run_pipeline,
)
from job_automation.jobs.domain.models import Job, JobPreferencesPayload
from job_automation.jobs.domain.sites import FormSiteConfigError, parse_form_sites
from job_automation.jobs.ports import (
    PROFILE_TITLE,
    BoardSearchResult,
    JobSearchPort,
    JobSearchResultEntry,
    ListJobResults,
    ReviewCancelled,
    RunJobSearch,
    SearchQuery,
)
from job_automation.orchestration.run_graph import latest_unfinished
from job_automation.resolve.application.service import ResolveService
from job_automation.shared.errors import ArtifactSizeLimitError, CandidateNotReadyError, DomainError
from job_automation.shared.llm import LLMPort, ModelRole
from job_automation.tailoring.application.service import Decision
from job_automation.tailoring.domain.documents import DocumentPair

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


def _revision(raw: str) -> int:
    value = int(raw)
    if value < 1:
        raise argparse.ArgumentTypeError("expected a positive revision")
    return value


def add_commands(actions: Any) -> None:
    """Register the saved-search, run, extract and tailor subcommands on the app's subparser group."""
    for action in ("preferences-create", "preferences-replace"):
        entry = actions.add_parser(action, allow_abbrev=False, label="search")
        source = entry.add_mutually_exclusive_group(required=True)
        source.add_argument("--input-file", type=Path, help="Read a private local JSON file.")
        source.add_argument("--json-stdin", action="store_true", help="Read JSON from stdin.")
        source.add_argument("--prompt", action="store_true", help="Enter JSON with terminal echo disabled.")
        if action == "preferences-replace":
            entry.add_argument("--preferences-id", required=True)
            entry.add_argument("--expected-revision", type=_revision, required=True)
    for action in ("preferences-show", "results"):
        entry = actions.add_parser(action, allow_abbrev=False, label="search")
        entry.add_argument("--preferences-id", required=True)
    actions.add_parser(
        "sources", allow_abbrev=False, help="Show supported discovery sources. This does not contact any site."
    )
    actions.add_parser("preferences-list", allow_abbrev=False, label="search")
    search = actions.add_parser("search", allow_abbrev=False, label="search")
    search.add_argument("--preferences-id", required=True)
    search.add_argument("--expected-revision", type=_revision, required=True)
    resume = actions.add_parser("resume-search", allow_abbrev=False, label="search")
    resume.add_argument("--preferences-id", required=True)
    resume.add_argument("--expected-revision", type=_revision, required=True)
    resume.add_argument("--run-id", required=True)
    review = actions.add_parser("document-review", allow_abbrev=False, help="Show or set the persisted review setting.")
    review.add_argument("--set", choices=("on", "off"), default=None)
    final = actions.add_parser("final-review", allow_abbrev=False, help="Show the manual-only submission policy.")
    final.add_argument("--set", choices=("on", "off"), default=None)
    run = actions.add_parser(
        "run", allow_abbrev=False, help="Search, tailor and, unless --no-form, apply to one posting at a time; report."
    )
    run.add_argument("--title", help="One title phrase; omit to search the titles of your profile.")
    run.add_argument(
        "--greenhouse-board", metavar="TOKEN",
        help="Debug: search 1–5 public Greenhouse boards instead of the catalog; comma-separated slugs, not URLs.",
    )
    run.add_argument("--location", help="CC (the country and remote open to it) or 'City, Region, CC' (onsite there).")
    run.add_argument(
        "--max-postings", type=int, choices=range(1, 4),
        help="Score the first N distinct results from one Greenhouse board; requires --no-form, or --no-submit"
        " to fill each form and stop before Submit.",
    )
    run.add_argument("--no-form", action="store_true", help="Stop after the tailored files; do not open the form.")
    run.add_argument(
        "--form-site",
        action="append",
        default=None,
        metavar="KIND",
        help="Keep only postings whose apply URL is this site (repeatable; overrides RUN_FORM_SITES).",
    )
    run.add_argument("--no-submit", action="store_true", help="Stop before submit (default); no click is made.")
    run.add_argument(
        "--resume",
        nargs="?",
        const="",
        default=None,
        metavar="RUN_ID",
        help="Continue an unfinished run (default: the latest unfinished one) from its checkpoint.",
    )
    extract = actions.add_parser("extract", allow_abbrev=False, help="Ingest a résumé and confirm the profile.")
    extract.add_argument("--resume-file", type=Path, required=True)
    extract.add_argument("--yes", action="store_true", help="Confirm the profile without asking.")
    tailor = actions.add_parser("tailor", allow_abbrev=False, help="Draft documents for ready postings.")
    tailor.add_argument("--preferences-id", default="")
    tailor.add_argument("--max-postings", type=_revision, default=None)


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
    "project_attribution": "a project is credited to an employer it was not done for",
    "date_mismatch": "a date in the document does not match the dates in your profile",
    "gap_admission": "the document admits a gap in your experience",
    "letter_resume_mismatch": "the cover letter names a tool or detail the résumé does not include",
    "commute_unconfirmed": "the cover letter claims a work arrangement (e.g. hybrid) the posting does not state",
    "fallback_master_resume": (
        "tailoring failed its checks: this is your master resume from your confirmed profile, written by code"
    ),
    "fallback_no_letter": "no cover letter passed the checks, so none will be attached",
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
    """Show both documents and pause the run until the user decides."""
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


async def _terminal_resolve_select(parked: list[Any]) -> dict[str, list[str]]:
    """List the parked postings; the user picks which to finish or close (x<n>); the rest stay parked."""
    print("\n=== PARKED POSTINGS ===")
    for number, entry in enumerate(parked, 1):
        suffix = "" if entry["resumable"] else " (cannot be resumed; close only)"
        print(f"{number}. {entry['employer']}: {', '.join(entry['reasons'])}{suffix}")
    raw = _ask("Numbers to finish, x<n> to close for good (others stay parked; q cancels): ").strip().lower()
    if raw == "q":
        raise ReviewCancelled
    parts = raw.replace(",", " ").split()
    picked = {int(part) for part in parts if part.isdigit()}
    dropped = {int(part[1:]) for part in parts if part[:1] == "x" and part[1:].isdigit()}
    finish = [e["job_key"] for n, e in enumerate(parked, 1) if n in picked and e["resumable"]]
    close = [e["job_key"] for n, e in enumerate(parked, 1) if n in dropped and n not in picked]
    return {"finish": finish, "close": close}


async def _terminal_resolve_ask(question: Any) -> str:
    """One open question; a blank answer leaves it unanswered."""
    return _ask(f"{question['label']} ")


def _manual_handoff() -> None:
    """Keep the filled page live until the user is finished with it. Never authorize a click."""
    print("\nStopped before Submit. Review the form in the browser. Only you can submit it.")
    try:
        input("When finished, press Enter to release the browser session: ")
    except EOFError:
        pass


async def _terminal_final_review(rows: tuple[tuple[str, str], ...]) -> Literal["submit", "changes"]:
    # A legacy form callback must never turn terminal input into submission authorization.
    raise ReviewCancelled


def _terminal_pronouns(options: tuple[str, ...]) -> str | None:
    """A numbered choice from the form's options or free text; blank input leaves the question unanswered."""
    for number, option in enumerate(options, 1):
        print(f"  {number}. {option}")
    raw = _ask("Pronouns (number, text, or blank to skip): ").strip()
    if not raw:
        return None
    if raw.isdigit() and 1 <= int(raw) <= len(options):
        return options[int(raw) - 1]
    return raw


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


def _run_counters(ports: PipelinePorts) -> AbstractContextManager[None]:
    """Collect model ports built inside the block into the built run's own counters (no-op for other ports)."""
    counters = ports.dispatched_calls
    return counters.collecting() if isinstance(counters, RunCounters) else nullcontext()


def attach_form_stage(
    settings: AppSettings,
    pipeline: PipelinePorts,
    *,
    pronouns: Callable[[tuple[str, ...]], str | None] | None,
    prompts: OwnerPrompts | None = None,
) -> tuple[PipelinePorts, BrowserRunSession]:
    """Wire the browser form stage and interrupt handler onto a pipeline; ``prompts`` replaces the terminal's."""
    pause = prompts.pause if prompts else partial(_terminal_pause, user=settings.mail_user)
    with _run_counters(pipeline):  # the form stage's model ports count toward this run only
        forms, documents = build_run_form_stage(
            settings, pause=pause, review=_terminal_final_review, pronouns=pronouns
        )
    return _with_interrupts(settings, pipeline, forms=forms, documents=documents, prompts=prompts)


def _unfinished_run(settings: AppSettings) -> str | None:
    """The latest run with a stored checkpoint (S18); fail-closed if the run-state file is unavailable."""
    saver = open_run_state(settings.app_data_root)
    try:
        return latest_unfinished(saver)
    finally:
        saver.conn.close()


def _resume_target(settings: AppSettings, given: str | None) -> str | None:
    """The run to resume: the given id, else the latest unfinished one; its folder is what the ports must read."""
    return given or _unfinished_run(settings)


def _with_interrupts(
    settings: AppSettings, ports: PipelinePorts, *, forms: FormsContainer, documents: TailoringContainer,
    prompts: OwnerPrompts | None = None,
) -> tuple[PipelinePorts, BrowserRunSession]:
    """The form-on run on the graph: terminal handler, run-scoped browser session, step API and user revise."""
    box = PairBox()

    @asynccontextmanager
    async def launch(key: str, url: str) -> AsyncIterator[PagePort]:
        from patchright.async_api import Error as BrowserError  # noqa: PLC0415

        if box.job is None or not box.holds(session, key):
            raise FormError("form:browser:no_job")
        if settings.public_start and forms.service.candidate() is None:
            raise FormError("form:browser:no_candidate")
        folder = settings.app_data_root / "output" / ports.run_id / key
        text = box.pair.resume.text if box.pair is not None else ""  # a local file only, never a model
        code: str | None = None
        try:
            async with _browser(settings, box.job, text, resume_pdf=folder / "resume.pdf") as (page, _path):
                yield page
        except BrowserError as exc:
            code = type(exc).__name__
        if code is not None:  # raised outside the handler: no vendor text, no __cause__, no __context__
            raise FormError(f"form:browser:{code}")

    session = BrowserRunSession(launch)
    handler = TerminalInterruptHandler(
        pause=prompts.pause if prompts else partial(_terminal_pause, user=settings.mail_user),
        final_review=_terminal_final_review,
        review=prompts.review if prompts else _terminal_review,
        box=box,
        session=session,
        select=prompts.select if prompts else _terminal_resolve_select,
        ask=prompts.ask if prompts else _terminal_resolve_ask,
        save_answer=ports.resolver.save_answer if isinstance(ports.resolver, ResolveService) else None,
    )
    revise = owner_revise(
        documents.service, target=box.target, render_resume=render_resume_pdf, render_letter=render_letter_pdf
    )
    wired = replace(
        ports,
        interrupts=handler,
        no_submit=True,
        on_form_ready=_manual_handoff,
        session=session,
        form_steps=forms.service,
        on_posting=box.set_posting,
        tailor=track_pairs(ports.tailor, box),
        # A bounded run keeps its writer calls inside the metered document attempts: no owner revision.
        revise=None if ports.max_postings is not None else track_revisions(revise, box),
    )
    return wired, session


async def _drive(
    pipeline: PipelinePorts,
    session: BrowserRunSession | None,
    *,
    max_requests: int,
    backoff: float,
    resume: bool = False,
    run_id: str | None = None,
    diary: RunDiary | None = None,
    did: Did | None = None,
) -> RunReport:
    """Run the pipeline or resume its checkpoint; the browser session lives on this loop and closes before it ends.

    With a ``diary``, the run's failures are collected and one diary entry is appended for the returned report or
    for an unexpected exception, which is then re-raised unchanged.
    """
    if session is not None:
        session.loop = asyncio.get_running_loop()
        if pipeline.session is None:
            pipeline = replace(pipeline, session=session)
    if diary is not None:
        pipeline = diary.attach(pipeline)
    try:
        if resume:
            report = await resume_pipeline(pipeline, run_id=run_id, max_requests=max_requests, backoff=backoff)
        else:
            report = await run_pipeline(pipeline, max_requests=max_requests, backoff=backoff)
    except Exception as exc:
        if diary is not None:
            diary.record_crash(did, run_id or str(getattr(pipeline, "run_id", "")), exc)
        raise
    finally:
        if session is not None:
            await session.aclose()
    if diary is not None:
        diary.record_run(did, report, prompt_version=str(getattr(pipeline, "prompt_version", "")))
    return report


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
        raw = _intake.read_file(args.resume_file, settings.max_resume_bytes, private=False)
    except OSError:
        print("extract: invalid_input", file=sys.stderr)
        return 1
    service = build_intake_container(settings, llm_port=llm_port).service
    asyncio.run(service.ingest_and_extract_resume(raw_bytes=raw, filename=args.resume_file.name))
    _intake._show_state(service.get_active_state())
    if not args.yes and confirm("Save profile? [y/N]: ").strip().lower() not in ("y", "yes"):
        print("extract: not_saved", file=sys.stderr)
        return 0
    state = service.get_active_state()
    candidate, review = state if state is not None else (None, None)
    if candidate is None or review is None:
        raise CandidateNotReadyError("candidate:review_missing")
    if not review.upfront_facts_reviewed:  # never confirmed from model output: the user supplies them
        print("extract: upfront_facts_pending (run profile, then confirm)", file=sys.stderr)
        return 0
    service.confirm_candidate_ready(
        ConfirmReadyCommand(candidate_id=candidate.candidate_id, expected_revision=candidate.revision),
    )
    _intake._show_state(service.get_active_state())
    return 0


_SOURCES = {
    "sources": [{"source": "greenhouse", "discovery": "public_api_start"}],
    "note": "Discovery support is separate from form support. No live checks were run by this command.",
}


class _NoSearch:
    """``tailor`` reads saved results only; a search here would be a bug."""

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


def run(
    args: argparse.Namespace, *, ports: CliPorts | None = None, start_settings: AppSettings | None = None
) -> int:
    container: JobSearchContainer | None = None
    try:
        if args.action == "sources":
            print(json.dumps(_SOURCES))
            return 0
        settings = start_settings or AppSettings()
        if args.action == "final-review":
            if args.set == "off":
                print("Submission is manual only. Final review cannot be disabled.", file=sys.stderr)
                return 2
            print(json.dumps({"final_review": True, "submission": "manual"}))
            return 0
        if args.action == "run" and ports is not None:
            print("run:offline_unsupported", file=sys.stderr)
            return 2
        if args.action == "extract":
            return _extract(args, settings, llm_port=None if ports is None else ports.llm["MODEL_EXTRACT"])
        if args.action == "tailor":
            return _tailor(args, settings, llm_port=None if ports is None else ports.llm["MODEL_WRITER"])
        if args.action == "run":  # bounded pipeline: tailor, then the form stage unless --no-form
            try:  # S35 D3: validated before any port, search or model call; the flag overrides the env
                form_sites = parse_form_sites(args.form_site or settings.run_form_sites)
            except FormSiteConfigError:
                print("config:form_site_invalid", file=sys.stderr)
                return 2
            resuming = args.resume is not None
            title, location = args.title or "", args.location or ""
            if args.max_postings is not None:
                # Only omitted flags inherit configured defaults; an explicit blank is not a valid query.
                title = (settings.run_title or PROFILE_TITLE) if args.title is None else args.title
                location = settings.run_location if args.location is None else args.location
                try:
                    if resuming or not (args.no_form or args.no_submit):  # S44B: a form run stops before Submit
                        raise ValueError
                    document_run_query(title, location, args.greenhouse_board, args.max_postings)
                except ValueError:
                    print("run:invalid_document_run", file=sys.stderr)
                    return 2
            target = _resume_target(settings, args.resume or None) if resuming else None
            earlier: dict[str, str] = {} if target is None else {"run_id": target}  # a fresh run adds no argument
            site_inputs: dict[str, Any] = {} if form_sites is None else {"form_sites": form_sites}  # no filter = absent
            if args.no_submit:  # the default run adds no argument (S35 D13)
                site_inputs["no_submit"] = True
            inputs: dict[str, Any] = {**earlier, **site_inputs}
            if args.max_postings is not None:
                inputs["max_postings"] = args.max_postings
            try:
                pipeline = build_pipeline_ports(
                    settings, title=title, location=location, greenhouse_board=args.greenhouse_board, **inputs
                )
            except ValueError as exc:
                if str(exc) != INDEED_REMOVED:
                    raise
                print(INDEED_REMOVED, file=sys.stderr)  # a run folder from the removed Indeed search
                return 2
            session: BrowserRunSession | None = None
            if settings.public_start and args.no_form and args.max_postings is None:
                # Never create a durable checkpoint that a later interactive run could resume into a live form.
                pipeline = replace(pipeline, provisional=True, checkpointer=None, resolver=None, no_submit=True)
            if not args.no_form:
                pipeline, session = attach_form_stage(
                    settings, pipeline, pronouns=None if settings.public_start else _terminal_pronouns
                )
            limit, backoff = settings.search_max_requests, settings.search_backoff_seconds
            report = asyncio.run(
                _drive(
                    pipeline, session, max_requests=limit, backoff=backoff,
                    resume=resuming, run_id=target,
                    diary=build_run_diary(settings), did=did_from_run_args(args),
                )
            )  # fmt: skip
            path = settings.app_data_root / "output" / report.run_id / "report.json"
            for number, posting in enumerate(report.postings, 1):  # S35: one terminal line per posting, with its site
                print(f"{number}. site={posting.form_site or 'unknown'} last_step={posting.last_step}")
            summary = {
                "report": str(path), "stopped": report.stopped, "next_step": report.next_step,
                "loop_stop": report.loop_stop, "counts": report.counts.model_dump(mode="json"),
                "nothing_left": report.nothing_left,
            }  # fmt: skip
            print(json.dumps(summary))
            return 1 if report.stopped == "error" else 0
        if args.action in ("search", "resume-search") and ports is None:
            print("search:indeed_removed", file=sys.stderr)  # the preference search was Indeed-only; use `run`
            return 2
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

