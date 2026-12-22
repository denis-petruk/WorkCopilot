"""The `run` and `extract` commands, their terminal prompts and the browser form stage."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import sys
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import AbstractContextManager, asynccontextmanager, nullcontext
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import Any, Final, Literal, TypeVar

import docx
from pydantic import BaseModel, ValidationError

from job_automation.candidate.domain.intake import ConfirmReadyCommand
from job_automation.entrypoints import _intake, _set_aside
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
    RunCounters,
    TailoringContainer,
    build_intake_container,
    build_pipeline_ports,
    build_run_form_stage,
    document_run_query,
    open_run_state,
    owner_revise,
)
from job_automation.entrypoints.config import AppSettings
from job_automation.entrypoints.run_diary import Did, RunDiary, build_run_diary, did_from_run_args
from job_automation.forms.application.service import FormError
from job_automation.forms.domain.fill import GENERAL, question_text
from job_automation.forms.ports import PagePort
from job_automation.infrastructure.documents.pdf_writer import render_letter_pdf, render_resume_pdf
from job_automation.infrastructure.secrets.credentials import KeyringStore
from job_automation.jobs.application.pipeline import (
    PipelinePorts,
    RunReport,
    resume_pipeline,
    run_pipeline,
)
from job_automation.jobs.domain.models import Job
from job_automation.jobs.domain.sites import FormSiteConfigError, parse_form_sites
from job_automation.jobs.ports import (
    PROFILE_TITLE,
    JobSearchPort,
    ReviewCancelled,
)
from job_automation.orchestration.run_graph import latest_unfinished
from job_automation.resolve.application.service import ResolveService
from job_automation.shared.errors import CandidateNotReadyError, DomainError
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


def add_commands(actions: Any) -> None:
    """Register the run and extract subcommands on the app's subparser group."""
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
    extract.add_argument("--name", help=_intake.OWNER_NAME_HELP)
    extract.add_argument("--yes", action="store_true", help="Confirm the profile without asking.")


def _ask(prompt: str) -> str:
    try:
        return input(prompt)
    except EOFError:
        raise ReviewCancelled from None


FLAG_HINTS: Final[Mapping[str, str]] = {
    "documents_outdated": "These documents were made before you last checked your résumé, so their text is not "
    "sent for a rewrite. Choosing rewrite or approve writes both again from your reviewed profile.",
    "unsupported_number": "A number here is not in your profile. Check it.",
    "unsupported_tech": "A tool or technology here is not in your profile. Check it.",
    "status_mismatch": "A qualification is described as finished or expected differently from your profile.",
    "ownership_mismatch": "It may say you built something that you only used or connected.",
    "unsupported_summary": "The summary claims something that is not in your profile.",
    "placeholder_in_output": "A blank such as [Name] was left in the text.",
    "letter_shape": "The letter is laid out differently than usual. Read it through before you approve it.",
    "bullet_dropped": "One line about your work was left out because it could not be checked against your profile.",
    "position_fallback": "One job shows a line straight from your profile instead of a rewritten one.",
    "unsupported_employer": "It names an employer that is not in your profile.",
    "resume_over_one_page": "The résumé is longer than one page.",
    "letter_length": "The cover letter is too short or too long.",
    "banned_phrase": "It uses a worn-out phrase you may want removed.",
    "project_attribution": "A personal project is described as work done for an employer.",
    "date_mismatch": "A date does not match your profile.",
    "gap_admission": "The text apologises for experience you do not have.",
    "letter_resume_mismatch": "The letter mentions something the résumé does not.",
    "commute_unconfirmed": "The letter talks about office or remote work in a way the posting does not.",
    "fallback_master_resume": (
        "The tailored résumé did not pass the checks, so this is your full résumé from your confirmed profile."
    ),
    "fallback_no_letter": "No cover letter passed the checks, so none will be attached.",
}
_OTHER_FLAG: Final = "Something here needs your check."


def flag_text(code: str) -> str:
    return FLAG_HINTS.get(code, _OTHER_FLAG)


def plain_reason(code: str) -> str:
    """Why a posting is waiting, in words."""
    if code.startswith("MISSING:"):
        return f"waiting for your answer: {question_text(code.partition(':')[2])}"
    if "CAPTCHA" in code:
        return "a CAPTCHA was not completed"
    if "SUBMIT_UNCONFIRMED" in code:
        return "it may already be submitted: check your email before trying again"
    return "the form could not be completed"


def scope_note(scope: str) -> str:
    """Where an answer is saved, told to the owner when it is asked."""
    if scope == "profile":
        return "kept in your profile"
    return "used for every employer that asks this" if scope == GENERAL else f"saved for {scope} only"


def review_warnings(pair: DocumentPair) -> tuple[str, ...]:
    """One display line per flag on either document; flags never block approval."""
    return tuple(
        f"  ! {label}: {flag_text(code)}"
        for label, document in (("résumé", pair.resume), ("cover letter", pair.letter))
        for code in document.flags
    )


async def _terminal_review(pair: DocumentPair) -> Decision:
    """Show both documents and pause the run until the user decides."""
    print(f"\n=== RESUME (r{pair.resume.revision}) ===\n{pair.resume.text}")
    print(f"\n=== LETTER (r{pair.letter.revision}) ===\n{pair.letter.text}\n")
    warnings = review_warnings(pair)
    for line in warnings:
        print(line)
    if warnings:
        print()
    while True:
        choice = _ask("[a]pprove, rewrite [r]ésumé, rewrite [l]etter: ").strip().lower()[:1]
        if choice == "a":
            return Decision("approve")
        if choice in ("r", "l"):  # the writer reads no typed text, so none is asked for
            return Decision("revise", "resume" if choice == "r" else "letter")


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
        print(f"{number}. {entry['employer']}: {'; '.join(map(plain_reason, entry['reasons']))}{suffix}")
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
    return _ask(f"{question['label']} ({scope_note(str(question['scope']))}) ")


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
            settings, pause=pause, review=_terminal_final_review, pronouns=pronouns,
            hand_over=prompts is not None,  # `auto` and the web page: the owner takes over the open form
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
    show = prompts.review if prompts else _terminal_review

    async def review(pair: DocumentPair) -> Decision:
        if not documents.service.outdated(pair):
            return await show(pair)
        flags = (*pair.resume.flags, "documents_outdated")
        decision = await show(pair.model_copy(update={"resume": pair.resume.model_copy(update={"flags": flags})}))
        # old text also reaches the form writer, so approving it writes the documents again instead
        return Decision("revise", decision.kind) if decision.action == "approve" else decision

    handler = TerminalInterruptHandler(
        pause=prompts.pause if prompts else partial(_terminal_pause, user=settings.mail_user),
        review=review,
        box=box,
        session=session,
        select=prompts.select if prompts else _terminal_resolve_select,
        ask=prompts.ask if prompts else _terminal_resolve_ask,
        save_answer=ports.resolver.save_answer if isinstance(ports.resolver, ResolveService) else None,
        mark_submitted=partial(_set_aside.record_submitted, settings),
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
    ask = confirm if sys.stdin.isatty() else None
    _intake.with_owner_name(
        lambda name: _intake.with_send_review(
            lambda private, released: asyncio.run(
                service.ingest_and_extract_resume(
                    raw_bytes=raw, filename=args.resume_file.name, owner_name=name,
                    private_lines=private, released_lines=released,
                )
            ),
            ask,
        ),
        args.name,
        ask,
    )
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


def run(
    args: argparse.Namespace, *, ports: CliPorts | None = None, start_settings: AppSettings | None = None
) -> int:
    try:
        settings = start_settings or AppSettings()
        if args.action == "run" and ports is not None:
            print("run:offline_unsupported", file=sys.stderr)
            return 2
        if args.action == "extract":
            return _extract(args, settings, llm_port=None if ports is None else ports.llm["MODEL_EXTRACT"])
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
        raise ValueError("run:unknown_action")
    except DomainError as error:
        print(f"run: {type(error).__name__}", file=sys.stderr)
        return 1
    except (EOFError, getpass.GetPassWarning, OSError, ValidationError, ValueError):
        print("run: invalid_input", file=sys.stderr)
        return 1

