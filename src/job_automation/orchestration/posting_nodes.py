"""The first two steps: search the boards, then match each posting against the profile."""

from __future__ import annotations

import asyncio
from typing import Any, Final

from job_automation.jobs.application.pipeline import ruled_out
from job_automation.jobs.domain.models import Job, ProviderPosting
from job_automation.orchestration.run_context import RunContext, error_code
from job_automation.orchestration.run_edges import OutcomeRecord, OutcomeStatus, RunState
from job_automation.shared.errors import DomainError
from job_automation.shared.llm import LLMSchemaError, LLMUnavailable

AT_ONCE: Final = 8  # postings read at the same time; their requests still start 1.6 seconds apart
READING_S: Final = 30.0  # then the best posting so far gets its documents, and the next round reads the rest
_FINAL: Final = ("jd_not_found", "extraction_invalid")  # the same again on the next run

_Out = tuple[OutcomeStatus, str]  # why a posting is out


async def search(run: RunContext, state: RunState) -> dict[str, Any]:
    """One reading of the boards, without anything already applied to, skipped or possibly sent."""
    run.say("searching", "Looking through the job boards.")
    run.found = {posting.key: posting for posting in await run.ports.search()}
    if run.found:
        run.say("searching", f"Checking {len(run.found)} against your résumé.")
    return {"queue": list(run.found)}


async def _score(run: RunContext, posting: ProviderPosting) -> Job | _Out:
    ports = run.ports
    if posting.country not in ports.facts.countries:
        return "skipped", "form:NOT_YOUR_COUNTRY"  # neither lives there nor is a citizen
    try:
        jd = await ports.describe(posting)
        model = await ports.read(posting, jd)
    except LLMUnavailable:
        raise
    except (DomainError, ValueError, OSError) as exc:  # tried again on a later run, unless the posting is gone
        code = "extraction_invalid" if isinstance(exc, LLMSchemaError) else error_code(exc)
        return "skipped" if code in _FINAL else "failed", code
    if (reason := ruled_out(model, ports.facts)) is not None:
        return "skipped", reason
    return Job(posting=posting, text=jd, asks=model)


async def match(run: RunContext, state: RunState) -> dict[str, Any]:
    """The postings, a few at a time: ruled out as early and as cheaply as possible, or kept for ranking. It ends early
    when time is up and one fits. What was not read is not recorded, so the next round finds it again."""
    places, outage = asyncio.Semaphore(AT_ONCE), list[LLMUnavailable]()

    async def score(key: str) -> Job | _Out:
        async with places:
            if outage:  # the service is down: the next posting is not sent into it
                raise outage[0]
            try:
                return await _score(run, run.found[key])
            except LLMUnavailable as exc:
                outage.append(exc)
                raise

    clock = asyncio.get_running_loop().time
    readings = {key: asyncio.create_task(score(key)) for key in state["queue"]}
    left, fits, end = set(readings.values()), False, clock() + READING_S
    try:
        while left and not (fits and clock() >= end):
            wait = max(0.0, end - clock()) if fits else None
            done, left = await asyncio.wait(left, timeout=wait, return_when=asyncio.FIRST_COMPLETED)
            fits = any([isinstance(reading.result(), Job) for reading in done]) or fits  # an outage is raised here
    finally:  # Stop, an outage or the end of the time: nothing more is read
        for reading in left:
            reading.cancel()
        await asyncio.gather(*readings.values(), return_exceptions=True)
    for key, reading in readings.items():
        if reading in left:
            continue
        if isinstance(result := reading.result(), Job):
            run.jobs[key] = result
        else:
            run.statuses.append(result[0])
            run.ports.outcomes.record(run.ports.run_id, run.found[key].identity, OutcomeRecord(
                *result, run.ports.versions, key
            ))  # fmt: skip
    best = sorted(run.jobs, key=lambda key: -run.jobs[key].asks.score)  # equal ones stay in the order they were found
    return {"queue": [], "ranked": best}
