"""The first two steps: search the boards, then match each posting against the profile."""

from __future__ import annotations

import asyncio
from typing import Any, Final

from job_automation.jobs.application.pipeline import (
    Scored,
    posting_key,
    rank,
    ruled_out,
    unhandled,
)
from job_automation.jobs.domain.models import JobModel, ProviderPosting
from job_automation.orchestration.run_context import RunContext, error_code, folder_key
from job_automation.orchestration.run_edges import OutcomeRecord, OutcomeStatus, RunState
from job_automation.shared.errors import DomainError
from job_automation.shared.llm import LLMUnavailable
from job_automation.shared.threads import in_thread

AT_ONCE: Final = 3  # postings read at the same time
_FINAL: Final = ("jd_blocked", "jd_not_found", "extraction_invalid")  # the same again on the next run


class _Ruled(Exception):
    """This posting is out, for ``reason``."""

    def __init__(self, reason: str, status: OutcomeStatus = "skipped") -> None:
        super().__init__(reason)
        self.reason, self.status = reason, status


class PostingNodes:
    def __init__(self, run: RunContext) -> None:
        self.run = run

    async def search(self, state: RunState) -> dict[str, Any]:
        """One reading of the boards, without anything already applied to, skipped or possibly sent."""
        run, ports = self.run, self.run.ports
        run.say("searching", "Looking through the job boards.")
        found = unhandled(await ports.search(), ports.outcomes.latest(), ports.versions)
        run.found = {folder_key(posting_key(posting)): posting for posting in found}
        if found:
            run.say("searching", f"Checking {len(found)} against your résumé.")
        return {"queue": list(run.found)}

    async def match(self, state: RunState) -> dict[str, Any]:
        """Every posting, a few at a time: ruled out as early and as cheaply as possible, or kept for ranking."""
        run, places = self.run, asyncio.Semaphore(AT_ONCE)
        run.step, outage = "match", list[LLMUnavailable]()

        async def score(key: str) -> Scored:
            async with places:
                if outage:  # the service is down: the next posting is not sent into it
                    raise outage[0]
                try:
                    return await self._score(key, run.found[key])
                except LLMUnavailable as exc:
                    outage.append(exc)
                    raise

        readings = [(key, asyncio.create_task(score(key))) for key in state["queue"]]
        try:
            for key, reading in readings:  # settled in the order they were found, whichever is read first
                try:
                    run.scored[key] = await asyncio.shield(reading)  # Stop reaches all of them at once, below
                except _Ruled as out:
                    self._rule_out(key, out)
        finally:  # Stop or an outage: nothing more is read
            for _, reading in readings:
                reading.cancel()
            await asyncio.gather(*(reading for _, reading in readings), return_exceptions=True)
        return {"queue": [], "ranked": [item.key for item in rank(list(run.scored.values()))]}

    def _rule_out(self, key: str, out: _Ruled) -> None:
        run = self.run
        run.report(key, out.status, out.reason)
        run.ports.outcomes.record(run.ports.run_id, posting_key(run.found[key]), OutcomeRecord(
            out.status, out.reason, run.ports.versions, key
        ))  # fmt: skip

    async def _score(self, key: str, posting: ProviderPosting) -> Scored:
        ports = self.run.ports
        if posting.country not in ports.facts.countries:
            raise _Ruled("form:COUNTRY_NOT_ANSWERED")  # its form asks what the owner has not said for that country
        try:
            jd = await ports.describe(posting)
            ports.save(key, "jd.json", {"title": posting.title, "company": posting.company, "text": jd})
            model: JobModel = await in_thread(lambda: asyncio.run(ports.read(posting, jd)))
        except LLMUnavailable:
            raise
        except (DomainError, ValueError, OSError) as exc:  # tried again on a later run, unless the posting is gone
            code = error_code(exc)
            raise _Ruled(code, "skipped" if code in _FINAL else "failed") from None
        ports.save(key, "match.json", model.model_dump(mode="json"))
        if (reason := ruled_out(model, ports.facts)) is not None:
            raise _Ruled(reason)
        return Scored(posting, posting_key(posting), key, jd, model)
