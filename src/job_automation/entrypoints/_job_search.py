"""The browser form stage, the pipeline driver and the words shared by the terminal and the page."""

from __future__ import annotations

import asyncio
import getpass
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import AbstractContextManager, asynccontextmanager, nullcontext
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Final, Literal

from job_automation.entrypoints import _set_aside
from job_automation.entrypoints._prompts import RunPrompts
from job_automation.entrypoints._run_driver import (
    BrowserRunSession,
    PairBox,
    TerminalInterruptHandler,
    track_pairs,
    track_revisions,
)
from job_automation.entrypoints.bootstrap import (
    FormsContainer,
    RunCounters,
    TailoringContainer,
    build_run_form_stage,
    owner_revise,
)
from job_automation.entrypoints.config import AppSettings
from job_automation.entrypoints.run_diary import Did, RunDiary
from job_automation.forms.application.service import FormError
from job_automation.forms.domain.fill import GENERAL
from job_automation.forms.ports import PagePort
from job_automation.infrastructure.documents.pdf_writer import render_letter_pdf, render_resume_pdf
from job_automation.infrastructure.secrets.credentials import KeyringStore
from job_automation.jobs.application.pipeline import (
    PipelinePorts,
    RunReport,
    run_pipeline,
)
from job_automation.jobs.domain.models import Job
from job_automation.jobs.ports import ReviewCancelled
from job_automation.resolve.application.service import ResolveService
from job_automation.tailoring.application.service import Decision
from job_automation.tailoring.domain.documents import DocumentPair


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
    # A legacy form callback must never turn terminal input into submission authorization.
    raise ReviewCancelled


@asynccontextmanager
async def _browser(
    settings: AppSettings, job: Job, *, resume_pdf: Path
) -> AsyncIterator[tuple[PagePort, str]]:
    """The job's page in a persistent browser profile plus its résumé file."""

    from job_automation.infrastructure.browser.chrome_page import ChromePage  # noqa: PLC0415

    page, runtime = await ChromePage.launch(job.apply_page, settings.app_data_root / "browser_profile")
    try:
        yield page, str(resume_pdf)
    finally:
        await page.page.context.close()
        await runtime.stop()


def _run_counters(ports: PipelinePorts) -> AbstractContextManager[None]:
    """Collect model ports built inside the block into the built run's own counters (no-op for other ports)."""
    counters = ports.dispatched_calls
    return counters.collecting() if isinstance(counters, RunCounters) else nullcontext()


def attach_form_stage(
    settings: AppSettings, pipeline: PipelinePorts, *, prompts: RunPrompts
) -> tuple[PipelinePorts, BrowserRunSession]:
    """Wire the browser form stage and the owner's ``prompts`` onto a pipeline."""
    with _run_counters(pipeline):  # the form stage's model ports count toward this run only
        forms, documents = build_run_form_stage(settings, pause=prompts.pause, review=_terminal_final_review)
    return _with_interrupts(settings, pipeline, forms=forms, documents=documents, prompts=prompts)


def _run_browser(settings: AppSettings, ports: PipelinePorts, box: PairBox) -> BrowserRunSession:
    """The run's one browser session, opened on the posting the graph is at."""

    @asynccontextmanager
    async def launch(key: str, url: str) -> AsyncIterator[PagePort]:
        from patchright.async_api import Error as BrowserError  # noqa: PLC0415

        if box.job is None or not box.holds(session, key):
            raise FormError("form:browser:no_job")
        folder = settings.app_data_root / "output" / ports.run_id / key
        code: str | None = None
        try:
            async with _browser(settings, box.job, resume_pdf=folder / "resume.pdf") as (page, _path):
                yield page
        except BrowserError as exc:
            code = type(exc).__name__
        if code is not None:  # raised outside the handler: no vendor text, no __cause__, no __context__
            raise FormError(f"form:browser:{code}")

    session = BrowserRunSession(launch)
    return session


def _reviewer(
    documents: TailoringContainer, show: Callable[[DocumentPair], Awaitable[Decision]]
) -> Callable[[DocumentPair], Awaitable[Decision]]:
    """The owner's review, warned when the documents predate the last check of the résumé."""

    async def review(pair: DocumentPair) -> Decision:
        if not documents.service.outdated(pair):
            return await show(pair)
        flags = (*pair.resume.flags, "documents_outdated")
        decision = await show(pair.model_copy(update={"resume": pair.resume.model_copy(update={"flags": flags})}))
        # old text also reaches the form writer, so approving it writes the documents again instead
        return Decision("revise", decision.kind) if decision.action == "approve" else decision

    return review


def _with_interrupts(
    settings: AppSettings, ports: PipelinePorts, *, forms: FormsContainer, documents: TailoringContainer,
    prompts: RunPrompts,
) -> tuple[PipelinePorts, BrowserRunSession]:
    """The run on the graph: the owner's prompts, the run-scoped browser session, step API and user revise."""
    box = PairBox()
    session = _run_browser(settings, ports, box)
    handler = TerminalInterruptHandler(
        pause=prompts.pause,
        review=_reviewer(documents, prompts.review),
        box=box,
        session=session,
        select=prompts.select,
        ask=prompts.ask,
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
        session=session,
        form_steps=forms.service,
        on_posting=box.set_posting,
        tailor=track_pairs(ports.tailor, box),
        revise=track_revisions(revise, box),
    )
    return wired, session


async def _drive(
    pipeline: PipelinePorts,
    session: BrowserRunSession,
    *,
    max_requests: int,
    backoff: float,
    diary: RunDiary | None,
    did: Did,
) -> RunReport:
    """Run the pipeline; the browser session lives on this loop and closes before it ends.

    With a ``diary``, the run's failures are collected and one diary entry is appended for the returned report or
    for an unexpected exception, which is then re-raised unchanged.
    """
    session.loop = asyncio.get_running_loop()
    if diary is not None:
        pipeline = diary.attach(pipeline)
    try:
        report = await run_pipeline(pipeline, max_requests=max_requests, backoff=backoff)
    except Exception as exc:
        if diary is not None:
            diary.record_crash(did, str(getattr(pipeline, "run_id", "")), exc)
        raise
    finally:
        await session.aclose()
    if diary is not None:
        diary.record_run(did, report, prompt_version=str(getattr(pipeline, "prompt_version", "")))
    return report
