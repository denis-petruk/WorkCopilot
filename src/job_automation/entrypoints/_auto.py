"""`auto`: search, prepare and fill until nothing is left.

The run stops for the owner only: to approve each résumé and letter, to answer what only they know, to pass a
CAPTCHA, and to click Submit themselves.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from functools import partial
from typing import Any, Final

from job_automation.entrypoints import _job_search, _set_aside
from job_automation.entrypoints._prompts import HandoffResult, OwnerPrompts, RunEvent
from job_automation.entrypoints._run_driver import BrowserRunSession
from job_automation.entrypoints.bootstrap import (
    MAX_RUN_POSTINGS,
    build_intake_container,
    build_pipeline_ports,
    build_tailoring_container,
)
from job_automation.entrypoints.config import AppSettings, PreflightError, require_form_model
from job_automation.entrypoints.run_diary import Did, build_run_diary
from job_automation.forms.application.service import FillStep, FormCursor
from job_automation.forms.domain.fill import question_text
from job_automation.forms.ports import PageError, PagePort
from job_automation.infrastructure.documents.pdf_writer import render_letter_pdf, render_resume_pdf
from job_automation.infrastructure.locking.local_lock import AdvisoryLock
from job_automation.infrastructure.storage.outcome_repo import SQLiteOutcomeStore
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.jobs.application.pipeline import NEXT_STEPS, PipelinePorts, RunReport, TailoredPosting
from job_automation.jobs.domain.models import Job
from job_automation.jobs.domain.sites import FormSiteConfigError, parse_form_sites
from job_automation.jobs.ports import FormStepPort, ReviewCancelled
from job_automation.orchestration.run_edges import ParkedItem, QuestionItem
from job_automation.resolve.application.service import PROFILE, ResolveService
from job_automation.shared import llm_retry
from job_automation.shared.errors import DomainError
from job_automation.shared.llm import LLMSchemaError, LLMUnavailable
from job_automation.tailoring.application.files import document_files
from job_automation.tailoring.application.service import Decision, TailoringService
from job_automation.tailoring.domain.documents import DocumentPair
from job_automation.tailoring.ports import Kind

PER_CYCLE: Final = 5  # postings prepared from one reading of the boards
STALL_LIMIT: Final = 3  # cycles with nothing newly settled before the run gives up
OUTAGE_WAITS: Final = (300.0, 900.0, 1800.0)  # pauses for a rate limit or outage that outlasted the retries
_ERROR_PAUSE: Final = 60.0
_PAGE_TIMEOUT_S: Final = 60.0
_UNAVAILABLE: Final = ("run:model_unavailable", "run:greenhouse_search_incomplete:rate_limited")
_YES_NO: Final = ("y", "yes", "n", "no")

OnEvent = Callable[[RunEvent], None]


@dataclass
class _Owner:
    """The owner's prompts for one `auto` session, with events and what was already asked or retried."""

    prompts: OwnerPrompts
    on_event: OnEvent
    stop: threading.Event
    cancelled: bool = False
    asked: set[str] = field(default_factory=set)  # a question is asked once per session
    said: set[tuple[str, str]] = field(default_factory=set)  # progress lines already shown this round
    attempted: set[str] = field(default_factory=set)  # parked postings already reopened this session
    remaining: Callable[[], int] = lambda: PER_CYCLE  # applications left under today's cap
    repeat_of: Callable[[Job], Mapping[str, str] | None] = lambda job: None  # an earlier application to it
    job: Job | None = None

    def say(self, kind: Any, text: str, *, once: bool = False, to_complete: tuple[str, ...] = ()) -> None:
        job = self.job
        if once:
            key = ("" if job is None else job.job_id, text)
            if key in self.said:
                return
            self.said.add(key)
        about = {} if job is None else {
            "job_key": job.job_id, "company": job.posting.company, "title": job.posting.title, "url": job.apply_page,
        }  # fmt: skip
        self.on_event(RunEvent(kind, text, to_complete=to_complete, **about))

    @property
    def halted(self) -> bool:
        return self.cancelled or self.stop.is_set()

    async def review(self, pair: DocumentPair) -> Decision:
        if self.halted:
            raise ReviewCancelled
        if not await self._apply_again():
            self.say("skipped", "Skipped, because you’ve applied to this one before.")
            return Decision("skip")
        self.say("documents", "The résumé and letter are ready for you to read.", once=True)
        try:
            decision = await self.prompts.review(pair)
        except (ReviewCancelled, EOFError):
            self.cancelled = True
            raise
        if decision.action == "skip":
            self.say("skipped", "You skipped it, so it won’t come up again.")
        return decision

    async def handoff(self, job_key: str, submitted: Callable[[], bool]) -> HandoffResult:
        return await self.prompts.handoff(job_key, submitted)

    async def pause(self, reason: str) -> bool:
        self.say("waiting", "The site needs you in the Chrome window, probably to show you’re human.")
        try:
            done = await self.prompts.pause(reason)
        except (ReviewCancelled, EOFError):
            self.cancelled = True
            raise
        if self.halted:  # stopping is neither "done" nor "give up": the posting is offered again
            raise ReviewCancelled
        return done

    async def confirm(self, question_id: str, label: str) -> bool | None:
        """A yes or no only the owner can give; ``None`` when they give neither."""
        question = QuestionItem(id=question_id, scope=PROFILE, label=label, choices=["yes", "no"])
        try:
            for _ in range(3):
                answer = str(await self.prompts.ask(question)).strip().casefold()
                if answer in _YES_NO:
                    return answer.startswith("y")
                if not answer or self.halted:
                    break
        except (ReviewCancelled, EOFError):
            self.cancelled = True
        return None

    async def may_fill(self) -> bool:
        """Checked again before every form: twins and reopened postings may only now be repeats."""
        try:
            return await self._apply_again()
        except ReviewCancelled:  # stopped at the question: not filled, kept aside and listed for the owner
            return False

    async def _apply_again(self) -> bool:
        """A repost or twin of a job already applied to needs an explicit yes."""
        job = self.job
        if job is None or f"repeat|{job.job_id}" in self.asked or (earlier := self.repeat_of(job)) is None:
            return True
        where = f" in {earlier['location']}" if earlier.get("location") else ""
        yes = await self.confirm(
            f"repeat|{job.job_id}",
            f"You’ve already applied to {earlier.get('title')} at {earlier.get('company')}{where}, and this looks like "
            "the same job posted again. Want to apply again?",
        )
        if self.halted:
            raise ReviewCancelled
        if yes:
            self.asked.add(f"repeat|{job.job_id}")  # a rewrite is not asked about again
        return bool(yes)

    async def select(self, parked: list[ParkedItem]) -> dict[str, list[str]]:
        """Reopen, without asking, the postings that wait only for an answer. Nothing is ever closed here."""
        waiting = [
            e["job_key"] for e in parked
            if e["resumable"] and e["job_key"] not in self.attempted and any("MISSING:" in r for r in e["reasons"])
        ]  # fmt: skip
        finish = [] if self.halted else waiting[: max(0, self.remaining())]
        self.attempted.update(finish)
        return {"finish": finish, "close": []}

    async def ask(self, question: QuestionItem) -> str:
        """One question only the owner can answer; blank leaves it open. Legal facts need a plain yes or no."""
        if question["id"] in self.asked or self.halted:
            return ""
        self.asked.add(question["id"])
        self.say("waiting", f"Only you can answer this one: {question_text(question['label'])}")
        try:
            for _ in range(3):
                answer = str(await self.prompts.ask(question)).strip()
                if question["scope"] != PROFILE or not answer or answer.casefold() in _YES_NO:
                    return answer
                self.say("waiting", "Just yes or no here, or leave it blank.")
        except (ReviewCancelled, EOFError):
            self.cancelled = True
        return ""


def _with_fallback(
    tailor: Callable[[Job], Awaitable[Mapping[str, str | bytes] | TailoredPosting]],
    service: TailoringService,
    owner: _Owner,
) -> Callable[[Job], Awaitable[Mapping[str, str | bytes] | TailoredPosting]]:
    """45e: when tailoring still fails its checks, the owner reviews the flagged master résumé instead."""

    async def wrapped(job: Job) -> Mapping[str, str | bytes] | TailoredPosting:
        owner.job = job
        owner.say("posting", "Writing your résumé and letter.")
        try:
            result = await tailor(job)
        except LLMSchemaError:
            pair, calls = service.fallback(job, None), 1
        else:
            if not (isinstance(result, TailoredPosting) and result.gate == "parked" and result.pair is not None):
                return result
            pair, calls = service.fallback(job, result.pair), result.gate_calls
        owner.say("documents", "The new résumé didn’t pass its checks, so you’ll see your full one instead.")
        files = dict(
            document_files(pair, job, render_resume=render_resume_pdf, render_letter=render_letter_pdf, today=None)
        )
        return TailoredPosting(files, pair.resume.flags, pair.letter.flags, "revised", (), calls, pair=pair)

    return wrapped


class _FormSteps:
    """The form step API as `auto` uses it: it fills, it never submits, and an outage is not the posting's fault."""

    def __init__(self, inner: FormStepPort, owner: _Owner) -> None:
        self.inner, self.owner = inner, owner

    async def fill(
        self, page: PagePort, job: Job, pair: DocumentPair, cursor: FormCursor | None, *, resume_path: str,
        letter_path: str | None = None, recheck: bool = False, resume_context: str | None = None,
    ) -> FillStep:  # fmt: skip
        self.owner.job = job
        if not await self.owner.may_fill():
            self.owner.say("skipped", "Left alone, because it looks like a job you’ve already applied to.")
            untouched = FormCursor(job.job_id, 0, (), "review", None)
            return FillStep("parked", untouched, ("REPEAT_APPLICATION",))
        self.owner.say("form", "Filling in the form.", once=True)
        outages = llm_retry.give_ups()
        step = await self.inner.fill(
            page, job, pair, cursor, resume_path=resume_path, letter_path=letter_path, recheck=recheck,
            resume_context=resume_context,
        )  # fmt: skip
        if step.manual:
            names = ", ".join(name[:120] for name in step.manual)
            line = f"Fill these in yourself in Chrome: {names}."
            self.owner.say("waiting", line, to_complete=step.manual)
        if step.status == "parked":
            if llm_retry.give_ups() != outages:
                raise LLMUnavailable("forms:model_unavailable")  # the form service parks on any model error
            if any(reason.startswith("MISSING:") for reason in step.reasons):
                note = "This form has questions only you can answer. They’ll come up in a bit."
                self.owner.say("waiting", note, once=True)
        return step



def _handoff(session: BrowserRunSession, owner: _Owner) -> Callable[[], HandoffResult]:
    """The filled form goes to the owner; only a confirmation that appears after their click counts."""

    def hand_over() -> HandoffResult:
        found, loop = session.current(), session.loop
        if found is None or loop is None:
            return "not_submitted"
        key, page = found

        def on_page(call: Callable[[], Awaitable[Any]]) -> Any:
            async def run() -> Any:
                return await call()

            return asyncio.run_coroutine_threadsafe(run(), loop).result(_PAGE_TIMEOUT_S)

        def submitted() -> bool:
            try:
                return bool(on_page(page.submitted))
            except (PageError, TimeoutError):
                return False

        try:
            on_page(page.arm_confirmation)  # before the owner can click
        except (PageError, TimeoutError):
            owner.say("waiting", "Couldn’t read the page. Did you send it?")
        owner.say("waiting", "The form is filled in. Check it and press Submit yourself.")

        async def wait() -> HandoffResult:
            return await owner.handoff(key, submitted)

        try:
            answer = asyncio.run(wait())
        except (ReviewCancelled, EOFError):
            answer = "stop"
        if answer != "submitted" and submitted():  # the page says it went: never apply twice
            owner.cancelled = owner.cancelled or answer == "stop"
            answer = "submitted"
        if answer == "submitted":
            owner.say("submitted", "You sent it.")
            return "submitted"
        owner.say("skipped", (
            "Stopped before you answered. You’ll be asked next time if you sent this one."
            if answer == "stop" else "Not sent. It’s put aside for you."
        ))  # fmt: skip
        owner.cancelled = owner.cancelled or answer == "stop"
        return answer

    return hand_over


def _confirm_work_authorization(pipeline: PipelinePorts, owner: _Owner) -> None:
    """Ask the facts for the searched country before anything is scored: a model never answers them."""
    resolver, code = pipeline.resolver, pipeline.query.country_code
    if not isinstance(resolver, ResolveService) or pipeline.ready() is not None:
        return
    while (question := resolver.missing_authorization(code)) is not None:
        answer = asyncio.run(owner.ask(question))
        if not answer:
            return
        resolver.save_answer(question, answer)


def _ask_about_unconfirmed(settings: AppSettings, owner: _Owner) -> None:
    """A form handed over with no answer (stop, crash, error) may have been submitted: only the owner knows."""
    for key, facts in _set_aside.unconfirmed(settings):
        question_id = f"submitted|{key}"
        if owner.halted or question_id in owner.asked:
            continue
        owner.asked.add(question_id)
        job = f"{facts.get('title') or 'a job'} at {facts.get('company') or 'an unknown company'}"
        answer = asyncio.run(owner.confirm(question_id, f"Did you send your application for {job}?"))
        if answer is True:
            _set_aside.record_submitted(settings, key)
            owner.say("submitted", f"You sent {job}.")
        elif answer is False:
            _set_aside.reopen(settings, key)
            owner.say("waiting", f"It’ll come up again: {job}.")


def _settled(store: SQLiteOutcomeStore) -> set[tuple[str, str, str | None]]:
    """What is decided for good: a failed attempt is not progress."""
    return {(key, seen.outcome, seen.reason) for key, seen in store.latest().items() if seen.outcome != "failed"}


def _newly_settled(
    store: SQLiteOutcomeStore, before: set[tuple[str, str, str | None]]
) -> set[tuple[str, str, str | None]]:
    return _settled(store) - before


def _wait(seconds: float, owner: _Owner, sleep: Callable[[float], object]) -> None:
    while seconds > 0 and not owner.halted:
        sleep(min(1.0, seconds))
        seconds -= 1.0


def _summary(report: RunReport) -> str:
    skipped = sum(p.status == "skipped" for p in report.postings)
    parked = sum(p.status == "parked" for p in report.postings)
    text = f"This time: {report.counts.tailored} written, {report.counts.applied} sent, {parked} put aside"
    text += f", {skipped} skipped."
    if report.search.boards_failed:
        text += f" {report.search.boards_failed} job boards didn’t load this time."
    return text


_STOPPED: Final = ("Stopped, like you asked.", 0)
_Ending = tuple[str, int]  # the closing line and the exit code


def _run_round(
    settings: AppSettings,
    database: SQLiteDatabase,
    owner: _Owner,
    *,
    title: str,
    location: str,
    greenhouse_board: str | None,
    form_sites: frozenset[str] | None,
    diary_flags: tuple[str, ...],
) -> RunReport:
    """One reading of the boards: each posting is tailored, approved, filled and handed to the owner."""
    pipeline = build_pipeline_ports(
        settings, title=title, location=location, greenhouse_board=greenhouse_board, form_sites=form_sites
    )
    per_cycle = min(settings.run_max_postings or PER_CYCLE, MAX_RUN_POSTINGS, owner.remaining())
    tailoring = build_tailoring_container(settings, database).service
    pipeline = replace(
        pipeline, run_lock=None, checkpointer=None, run_max_postings=per_cycle, owner_submits=True,
        tailor=_with_fallback(pipeline.tailor, tailoring, owner),
    )  # fmt: skip
    _confirm_work_authorization(pipeline, owner)
    wired, session = _job_search.attach_form_stage(settings, pipeline, pronouns=None, prompts=owner)
    assert wired.form_steps is not None
    wired = replace(wired, on_form_ready=_handoff(session, owner), form_steps=_FormSteps(wired.form_steps, owner))
    return asyncio.run(
        _job_search._drive(
            wired, session, max_requests=settings.search_max_requests,
            backoff=settings.search_backoff_seconds, diary=build_run_diary(settings),
            did=Did("auto", diary_flags, "every matching posting is prepared and handed to the owner"),
        )
    )  # fmt: skip


@dataclass
class _Rounds:
    """Whether another round is worth it: outages waited out and rounds without progress."""

    owner: _Owner
    watch_minutes: float | None
    sleep: Callable[[float], object]
    stalled: int = 0
    outages: int = 0

    def after(self, report: RunReport, progressed: Callable[[], object]) -> _Ending | None:
        """How the session ends after this round, or None (having waited if needed) to go on."""
        if self.owner.halted or report.stopped == "paused":
            return _STOPPED
        if report.next_step == NEXT_STEPS["not_ready"]:
            return report.next_step, 1
        if report.error.startswith(_UNAVAILABLE):
            return self._outage()
        self.outages = 0
        if report.nothing_left:
            return self._nothing_left(report)
        self.stalled = 0 if progressed() else self.stalled + 1
        if self.stalled == STALL_LIMIT:
            return f"No progress in {STALL_LIMIT} rounds; see the report of run {report.run_id}.", 1
        if report.stopped == "error":
            self.owner.say("waiting", "Something broke. Trying again in a moment.")
            _wait(_ERROR_PAUSE, self.owner, self.sleep)
        return None

    def _outage(self) -> _Ending | None:
        if self.outages == len(OUTAGE_WAITS):
            return "Still no answer from the other end. Try again later.", 1
        wait, self.outages = OUTAGE_WAITS[self.outages], self.outages + 1
        self.owner.say("waiting", f"Things are busy on the other end. Waiting {wait / 60:.0f} minutes. No job is lost.")
        _wait(wait, self.owner, self.sleep)
        return None

    def _nothing_left(self, report: RunReport) -> _Ending | None:
        if not self.watch_minutes:
            missed = report.search.boards_failed
            unread = f" {missed} job boards didn’t load, so try again later." if missed else ""
            return f"That’s all of them. No matching jobs left.{unread}", 0
        self.owner.say("waiting", f"Nothing new right now. Looking again in {self.watch_minutes:g} minutes.")
        _wait(self.watch_minutes * 60, self.owner, self.sleep)
        self.stalled = 0
        return None


def _profile_problem(settings: AppSettings) -> str | None:
    container = build_intake_container(settings)
    found = container.service.get_active_state()
    if found is None:
        if container.repo.has_outdated_profile():
            return "Your saved profile is from an older version: run `load /path/to/resume.pdf` again."
        return "No résumé is loaded yet: run `load /path/to/resume.pdf` first."
    if found[0].intake_status != "ready":
        return "Your profile is not confirmed yet: check it with `profile`, then run `confirm`."
    return None


def _until_done(
    settings: AppSettings,
    database: SQLiteDatabase,
    store: SQLiteOutcomeStore,
    rounds: _Rounds,
    run_round: Callable[..., RunReport],
) -> _Ending:
    owner = rounds.owner
    while True:
        owner.job = None
        _ask_about_unconfirmed(settings, owner)
        if owner.halted:
            return _STOPPED
        if owner.remaining() <= 0:
            return f"That’s {settings.daily_application_cap} sent today, which is the daily limit.", 0
        owner.said.clear()
        owner.say("searching", "Looking through the job boards.")
        before = _settled(store)
        try:
            report = run_round(settings, database, owner)
        except (DomainError, ValueError, OSError) as exc:
            return f"It can’t start: {type(exc).__name__}: {exc}", 1
        owner.job = None
        owner.say("cycle", _summary(report))
        if ending := rounds.after(report, partial(_newly_settled, store, before)):
            return ending


def run_auto(
    settings: AppSettings,
    prompts: OwnerPrompts,
    on_event: OnEvent,
    stop: threading.Event,
    *,
    title: str = "",
    location: str = "",
    greenhouse_board: str | None = None,
    watch_minutes: float | None = None,
    sleep: Callable[[float], object] = time.sleep,
) -> int:
    """Run cycles until nothing is left, today's cap, `stop`, or no progress; 0 is a normal end."""
    owner = _Owner(prompts, on_event, stop)

    def finished(text: str, code: int = 0) -> int:
        owner.job = None
        owner.say("finished", text)
        return code

    try:
        require_form_model(settings, forms_enabled=True)
        form_sites = parse_form_sites(settings.run_form_sites)
    except (PreflightError, FormSiteConfigError) as exc:
        return finished(f"Something in your settings needs fixing: {exc.code}", 2)
    lease = AdvisoryLock(settings.app_data_root / "run.lock").try_acquire()
    if lease is None:
        return finished("WorkCopilot is already running. Let that one finish first.", 1)
    try:
        database = SQLiteDatabase(settings.app_data_root / "application.db")
        database.apply_migrations()
        store = SQLiteOutcomeStore(database, applied_identity=lambda _: False)

        def remaining() -> int:
            midnight = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
            return settings.daily_application_cap - store.applied_since(midnight)

        owner.remaining = remaining
        owner.repeat_of = partial(_set_aside.repeat_of, settings)
        if problem := _profile_problem(settings):
            return finished(problem, 1)
        run_round = partial(
            _run_round, title=title, location=location, greenhouse_board=greenhouse_board, form_sites=form_sites,
            diary_flags=("--watch",) if watch_minutes else (),
        )  # fmt: skip
        rounds = _Rounds(owner, watch_minutes, sleep)
        return finished(*_until_done(settings, database, store, rounds, run_round))
    finally:
        lease.release()


class TerminalPrompts:
    """The terminal's side of `OwnerPrompts`."""

    def __init__(self, mail_user: str = "") -> None:
        self.mail_user = mail_user
        self._rewrite: tuple[str, str, str] | None = None  # job, kind and the text the rewrite was asked for

    async def review(self, pair: DocumentPair) -> Decision:
        print(f"\n=== RÉSUMÉ ===\n{pair.resume.text}")
        print(f"\n=== COVER LETTER ===\n{pair.letter.text or '(none will be attached)'}\n")
        for line in _job_search.review_warnings(pair):
            print(line)
        asked, self._rewrite = self._rewrite, None
        if asked and asked[0] == pair.job_id and getattr(pair, asked[1]).text == asked[2]:
            print("The rewrite came out the same, so this is the version you already saw. Use it, or skip this job.")
        while True:
            choice = _job_search._ask("[a]pprove, rewrite [r]ésumé, rewrite [l]etter, [s]kip job, [q]uit: ")
            picked = choice.strip().lower()[:1]
            if picked == "a":
                return Decision("approve")
            if picked == "s":
                return Decision("skip")
            if picked in ("r", "l"):
                kind: Kind = "resume" if picked == "r" else "letter"
                self._rewrite = (pair.job_id, kind, getattr(pair, kind).text)
                return Decision("revise", kind)
            if picked == "q":
                raise ReviewCancelled

    async def pause(self, reason: str) -> bool:
        return await _job_search._terminal_pause(reason, user=self.mail_user)

    async def select(self, parked: list[Any]) -> dict[str, list[str]]:
        return await _job_search._terminal_resolve_select(parked)

    async def ask(self, question: Any) -> str:
        hint = "yes/no, " if list(question.get("choices") or ()) == ["yes", "no"] else ""
        note = _job_search.scope_note(str(question["scope"]))
        return _job_search._ask(f"{question['label']} ({hint}{note}; Enter to leave blank): ")

    async def handoff(self, job_key: str, submitted: Callable[[], bool]) -> HandoffResult:
        print("\nReview the form in the browser window and click Submit there yourself.")
        answer = _job_search._ask("Then press Enter here (s = stop the run): ").strip().lower()
        if submitted():
            return "submitted"
        if answer == "s":
            return "stop"
        said = _job_search._ask("No confirmation page was seen. Did you submit it? [y/N]: ")
        return "submitted" if said.strip().lower() in ("y", "yes") else "not_submitted"


def print_event(event: RunEvent) -> None:
    link = f" {event.url}" if event.kind == "posting" and event.url else ""
    print(f"- {event.text}{link}", flush=True)


__all__ = ["TerminalPrompts", "print_event", "run_auto"]
