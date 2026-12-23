"""The first two steps: search the boards, then match each posting against the profile."""

from __future__ import annotations

import asyncio
import hashlib
from typing import Any, Final

from job_automation.jobs.application.pipeline import Scored, posting_key, rank, ruled_out
from job_automation.jobs.domain.models import ProviderPosting
from job_automation.orchestration.run_context import RunContext, error_code
from job_automation.orchestration.run_edges import OutcomeRecord, OutcomeStatus, RunState
from job_automation.shared.errors import DomainError
from job_automation.shared.llm import LLMUnavailable
from job_automation.shared.threads import in_thread

AT_ONCE: Final = 3  # postings read at the same time
_FINAL: Final = ("jd_not_found", "extraction_invalid")  # the same again on the next run

_Out = tuple[OutcomeStatus, str]  # why a posting is out


async def search(run: RunContext, state: RunState) -> dict[str, Any]:
    """One reading of the boards, without anything already applied to, skipped or possibly sent."""
    run.say("searching", "Looking through the job boards.")
    # the short hashed name a posting's files are stored under
    run.found = {hashlib.sha256(posting_key(posting).encode()).hexdigest()[:12]: posting
                 for posting in await run.ports.search()}
    if run.found:
        run.say("searching", f"Checking {len(run.found)} against your résumé.")
    return {"queue": list(run.found)}


async def _score(run: RunContext, key: str, posting: ProviderPosting) -> Scored | _Out:
    ports = run.ports
    if posting.country not in ports.facts.countries:
        return "skipped", "form:COUNTRY_NOT_ANSWERED"  # its form asks what the owner has not said for that country
    try:
        jd = await ports.describe(posting)
        model = await in_thread(lambda: asyncio.run(ports.read(posting, jd)))
    except LLMUnavailable:
        raise
    except (DomainError, ValueError, OSError) as exc:  # tried again on a later run, unless the posting is gone
        code = error_code(exc)
        return "skipped" if code in _FINAL else "failed", code
    if (reason := ruled_out(model, ports.facts)) is not None:
        return "skipped", reason
    return Scored(posting, posting_key(posting), key, jd, model)


async def match(run: RunContext, state: RunState) -> dict[str, Any]:
    """Every posting, a few at a time: ruled out as early and as cheaply as possible, or kept for ranking."""
    places, outage = asyncio.Semaphore(AT_ONCE), list[LLMUnavailable]()

    async def score(key: str) -> Scored | _Out:
        async with places:
            if outage:  # the service is down: the next posting is not sent into it
                raise outage[0]
            try:
                return await _score(run, key, run.found[key])
            except LLMUnavailable as exc:
                outage.append(exc)
                raise

    readings = [asyncio.create_task(score(key)) for key in state["queue"]]
    try:
        results = await asyncio.gather(*readings)  # Stop reaches all of them at once
    finally:  # Stop or an outage: nothing more is read
        for reading in readings:
            reading.cancel()
        await asyncio.gather(*readings, return_exceptions=True)
    for key, result in zip(state["queue"], results, strict=True):
        if isinstance(result, Scored):
            run.scored[key] = result
        else:
            run.statuses.append(result[0])
            run.ports.outcomes.record(run.ports.run_id, posting_key(run.found[key]), OutcomeRecord(
                *result, run.ports.versions, key
            ))  # fmt: skip
    return {"queue": [], "ranked": [item.key for item in rank(list(run.scored.values()))]}
