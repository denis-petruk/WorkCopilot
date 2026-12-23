"""The whole search: one round after another until nothing is left, today's limit is reached or the owner stops it."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime
from typing import Final, NamedTuple

from job_automation.entrypoints.bootstrap import (
    app_database,
    build_outcome_store,
    build_search_planner,
    open_run,
    ready_candidate,
    resume_search_plan,
    search_facts,
)
from job_automation.entrypoints.config import AppSettings
from job_automation.entrypoints.run_diary import RunDiary, build_run_diary
from job_automation.infrastructure.locking.local_lock import AdvisoryLock
from job_automation.infrastructure.search.greenhouse import Listings
from job_automation.jobs.domain.search_plan import SearchPlan, plan_from_titles
from job_automation.orchestration.run_graph import run_round
from job_automation.orchestration.run_ports import Person, RunEvent, RunPorts, RunReport
from job_automation.shared.llm import LLMError

BUSY_WAIT_S: Final = 300.0  # one pause when NVIDIA or the job boards are still busy after the retries
_BUSY: Final = "run:greenhouse_search_incomplete:"
_WIDER: Final = 3  # new ideas asked for when a search runs dry


class Ending(NamedTuple):
    text: str
    ok: bool = True


def _summary(report: RunReport) -> str:
    text = f"This round: {report.count('applied')} sent, {report.count('skipped') + report.count('parked')} skipped"
    tries = report.count("failed")
    return text + (f", {tries} to try again." if tries else ".")


class _Ideas:
    """What to look for, asked of the model at the start and again whenever a search runs dry."""

    def __init__(self, settings: AppSettings, say: Callable[[RunEvent], None]) -> None:
        self._planner, self._say = build_search_planner(settings), say
        self._facts, self._held = search_facts(ready_candidate(app_database(settings)))
        self._tried: list[str] = []
        self._left = 1 + _WIDER

    async def next(self) -> SearchPlan | None:
        """A plan with something new in it. None: the model has no more ideas, or gave no usable answer."""
        if self._left == 0:
            return None
        self._left -= 1
        try:
            idea = await self._planner.plan(self._facts, self._tried)
        except LLMError:
            return None
        plan = plan_from_titles(idea.titles, idea.level, self._held)
        fresh = [title for title in plan.own_titles if title not in self._tried]
        if not fresh:
            return None
        self._tried += fresh
        self._say(RunEvent("note", f"Looking for: {', '.join(fresh)}. Up to {idea.level} level, "
                                   f"with about {idea.years_experience:g} years of experience."))
        return plan


def _resume_plan(settings: AppSettings) -> SearchPlan | None:
    try:
        return resume_search_plan(ready_candidate(app_database(settings)))
    except ValueError:  # no title and no known skill on the résumé
        return None


async def _round(ports: RunPorts, diary: RunDiary) -> RunReport:
    try:
        return await run_round(ports)
    except Exception as exc:
        diary.record_crash(ports.run_id, exc)
        raise


async def _rounds(settings: AppSettings, person: Person, say: Callable[[RunEvent], None],
                  title: str, location: str) -> Ending:
    store, diary = build_outcome_store(app_database(settings)), build_run_diary(settings)
    waited, listings = False, Listings()
    ideas = None if title else _Ideas(settings, say)
    plan = await ideas.next() if ideas else None  # without one, code reads the titles off the résumé

    def room() -> int:
        midnight = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
        return settings.daily_application_cap - store.applied_since(midnight)

    while room() > 0:
        ports = open_run(settings, person, title=title, location=location, say=say, room=room, diary=diary,
                         plan=plan, listings=listings)  # fmt: skip
        report = await _round(ports, diary)
        missed = report.search.boards_failed
        note = f" {missed} job boards didn’t load, so try again later." if missed else ""
        if report.stopped == "nothing_left":
            if ideas is not None and (wider := await ideas.next()) is not None:
                plan = wider
                continue
            if ideas is not None and plan is not None:  # the model's titles are narrow: look once by the résumé's own
                ideas, plan = None, _resume_plan(settings)
                if plan is not None:
                    say(RunEvent("note", f"Looking once more, by what your résumé says: {plan.describe()}."))
                    continue
            return Ending(f"That’s all of them. No matching jobs left.{note}")
        if report.stopped == "model_unavailable" or report.error.startswith(_BUSY):
            if waited:
                return Ending("Still no answer from the other end. Try again later. No job is lost.", ok=False)
            waited = True
            say(RunEvent("waiting", "Things are busy on the other end. Trying again in five minutes."))
            await asyncio.sleep(BUSY_WAIT_S)
            continue
        waited = False
        if report.stopped == "error":
            return Ending(f"It couldn’t go on ({report.error}).", ok=False)
        say(RunEvent("note", _summary(report)))
        if all(posting.status == "failed" for posting in report.postings):  # the next round would be the same
            return Ending("That’s it for now. The jobs that are left couldn’t be read. Try again later.")
    return Ending(f"That’s {settings.daily_application_cap} sent today, which is the daily limit.")


async def search_jobs(
    settings: AppSettings, person: Person, say: Callable[[RunEvent], None], *, title: str = "", location: str = ""
) -> Ending:
    """Cancel the task to stop it at any point."""
    lease = AdvisoryLock(settings.app_data_root / "run.lock").try_acquire()
    if lease is None:
        return Ending("WorkCopilot is already running. Let that one finish first.", ok=False)
    try:
        return await _rounds(settings, person, say, title, location)
    finally:
        lease.release()
