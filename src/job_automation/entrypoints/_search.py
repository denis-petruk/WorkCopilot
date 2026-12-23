"""The whole search: one round after another until nothing is left, today's limit is reached or the owner stops it."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime
from typing import Final, NamedTuple

from job_automation.entrypoints.bootstrap import app_database, build_outcome_store, open_run
from job_automation.entrypoints.config import AppSettings
from job_automation.entrypoints.run_diary import RunDiary, build_run_diary
from job_automation.infrastructure.locking.local_lock import AdvisoryLock
from job_automation.orchestration.run_graph import run_round
from job_automation.orchestration.run_ports import Person, RunEvent, RunPorts, RunReport

BUSY_WAIT_S: Final = 300.0  # one pause when NVIDIA or the job boards are still busy after the retries
_BUSY: Final = "run:greenhouse_search_incomplete:"


class Ending(NamedTuple):
    text: str
    ok: bool = True


def _summary(report: RunReport) -> str:
    text = f"This round: {report.count('applied')} sent, {report.count('skipped') + report.count('parked')} skipped"
    tries = report.count("failed")
    return text + (f", {tries} to try again." if tries else ".")


async def _round(ports: RunPorts, diary: RunDiary) -> RunReport:
    try:
        return await run_round(ports)
    except Exception as exc:
        diary.record_crash(ports.run_id, exc)
        raise


async def _rounds(settings: AppSettings, person: Person, say: Callable[[RunEvent], None],
                  title: str, location: str) -> Ending:
    store, diary = build_outcome_store(app_database(settings)), build_run_diary(settings)
    waited = False

    def room() -> int:
        midnight = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
        return settings.daily_application_cap - store.applied_since(midnight)

    while room() > 0:
        with open_run(settings, person, title=title, location=location, say=say, room=room, diary=diary) as ports:
            report = await _round(ports, diary)
        missed = report.search.boards_failed
        note = f" {missed} job boards didn’t load, so try again later." if missed else ""
        if report.stopped == "nothing_left":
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
