"""The whole search: one round after another until nothing is left, today's limit is reached or the owner stops it."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Final, NamedTuple

from job_automation.candidate.application.service import utc_now
from job_automation.candidate.domain.facts import facts_for_matching
from job_automation.entrypoints.bootstrap import app_database, model_port, open_run, ready_candidate
from job_automation.entrypoints.config import AppSettings
from job_automation.infrastructure.llm.search_planner import plan_search
from job_automation.infrastructure.locking.local_lock import exclusive
from job_automation.infrastructure.search.greenhouse import Listings
from job_automation.infrastructure.storage.outcome_repo import SQLiteOutcomeStore
from job_automation.jobs.domain.search_plan import SearchPlan, plan_from_titles
from job_automation.orchestration.run_graph import run_round
from job_automation.orchestration.run_ports import Person, RunEvent
from job_automation.shared.llm import LLMError

BUSY_WAIT_S: Final = 300.0  # one pause when NVIDIA or the job boards are still busy after the retries
_BOARDS_FAILED: Final = "run:greenhouse_search_failed"
_WIDER: Final = 3  # new ideas asked for when a search runs dry


class Ending(NamedTuple):
    text: str
    ok: bool = True


class _Ideas:
    """What to look for, asked of the model at the start and again whenever a search runs dry."""

    def __init__(self, settings: AppSettings, say: Callable[[RunEvent], None]) -> None:
        self._llm = model_port(settings, "MODEL_WRITER", traced_as="search_plan")
        profile = ready_candidate(app_database(settings))
        self._facts, self._say = facts_for_matching(profile, utc_now().date()), say
        self._held = [position.title for employer in profile.employment for position in employer.positions]
        self._tried: list[str] = []
        self._left = 1 + _WIDER

    async def next(self) -> SearchPlan | None:
        """A plan with something new in it. None: the model has no more ideas. Without a first answer the titles are
        the ones held so far."""
        if self._left == 0:
            return None
        self._left -= 1
        try:
            idea = await plan_search(self._llm, self._facts, self._tried)
            plan = plan_from_titles(idea.titles, idea.level)
        except LLMError:
            plan = plan_from_titles([] if self._tried else self._held)
        fresh = [title for title in plan.titles if title not in self._tried]
        if not fresh:
            return None
        self._tried += fresh
        self._say(RunEvent("note", f"Looking for: {', '.join(fresh)}."))
        return plan


async def _rounds(settings: AppSettings, person: Person, say: Callable[[RunEvent], None],
                  title: str, location: str, folder: Path) -> Ending:
    store = SQLiteOutcomeStore(app_database(settings))
    waited, listings = False, Listings()
    ideas = None if title else _Ideas(settings, say)
    plan = await ideas.next() if ideas else plan_from_titles([title])
    if plan is None or not plan.titles:
        return Ending("Couldn’t tell which jobs to look for. Type a job title and try again.", ok=False)

    def room() -> int:
        midnight = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
        return settings.daily_application_cap - store.applied_since(midnight)

    while room() > 0:
        report = await run_round(open_run(
            settings, person, plan=plan, location=location, say=say, room=room, folder=folder, listings=listings
        ))  # fmt: skip
        if report.stopped == "nothing_left":
            if ideas is not None and (wider := await ideas.next()) is not None:
                plan = wider
                continue
            return Ending("That’s all of them. No matching jobs left.")
        if report.stopped == "model_unavailable" or report.error == _BOARDS_FAILED:
            if waited:
                return Ending("Still no answer from the other end. Try again later. No job is lost.", ok=False)
            waited = True
            say(RunEvent("waiting", "Things are busy on the other end. Trying again in five minutes."))
            await asyncio.sleep(BUSY_WAIT_S)
            continue
        waited = False
        if report.stopped == "error":
            return Ending(f"It couldn’t go on ({report.error}).", ok=False)
        if all(status == "failed" for status in report.statuses):  # the next round would be the same
            return Ending("That’s it for now. The jobs that are left couldn’t be read. Try again later.")
    return Ending(f"That’s {settings.daily_application_cap} sent today, which is the daily limit.")


async def search_jobs(
    settings: AppSettings, person: Person, say: Callable[[RunEvent], None], *, title: str = "", location: str = ""
) -> Ending:
    """Cancel the task to stop it at any point."""
    with exclusive(settings.app_data_root / "run.lock") as ours:
        if not ours:
            return Ending("WorkCopilot is already running. Let that one finish first.", ok=False)
        with TemporaryDirectory(prefix="workcopilot-") as folder:  # the résumés and letters go when the search ends
            return await _rounds(settings, person, say, title, location, Path(folder).resolve())
