"""The first two steps: search the boards, then match each posting against the profile."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from typing import Any, Final

from job_automation.forms.application.service import posting_country
from job_automation.jobs.application.pipeline import (
    Scored,
    is_skip,
    posting_key,
    prescreen,
    rank,
    resolve_jd,
    unhandled,
    with_posting_facts,
)
from job_automation.jobs.domain.models import JobModel, MatchResult, ProviderPosting
from job_automation.jobs.domain.policies import match_job
from job_automation.orchestration.run_context import RunContext, error_code, folder_key
from job_automation.orchestration.run_edges import OutcomeRecord, OutcomeStatus, RunState
from job_automation.shared.errors import DomainError, ExtractionInvalid
from job_automation.shared.llm import LLMUnavailable
from job_automation.shared.threads import in_thread

AT_ONCE: Final = 3  # postings read at the same time


class _Ruled(Exception):
    """This posting is out, for ``reason``."""

    def __init__(self, reason: str, detail: str = "", status: OutcomeStatus = "skipped",
                 match: MatchResult | None = None) -> None:
        super().__init__(reason)
        self.reason, self.detail, self.status, self.match = reason, detail, status, match


class PostingNodes:
    def __init__(self, run: RunContext) -> None:
        self.run = run
        self.reading: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)  # one text is read once at a time

    async def search(self, state: RunState) -> dict[str, Any]:
        """One reading of the boards, without anything already applied to, skipped or possibly sent."""
        run, ports = self.run, self.run.ports
        run.say("searching", "Looking through the job boards.")
        found = unhandled(await ports.search(), ports.outcomes.latest(), ports.applied, ports.versions())
        run.found = {folder_key(posting_key(posting)): posting for posting in found}
        if found:
            run.say("searching", f"Checking {len(found)} against your résumé.")
        return {"queue": list(run.found)}

    async def match(self, state: RunState) -> dict[str, Any]:
        """Every posting, a few at a time: ruled out as early and as cheaply as possible, or kept for ranking."""
        run, places = self.run, asyncio.Semaphore(AT_ONCE)
        run.step, outage = "match", list[LLMUnavailable]()

        async def score(index: int, key: str) -> Scored:
            async with places:
                if outage:  # the service is down: the next posting is not sent into it
                    raise outage[0]
                try:
                    return await self._score(index, key, run.found[key])
                except LLMUnavailable as exc:
                    outage.append(exc)
                    raise

        readings = [(key, asyncio.create_task(score(index, key))) for index, key in enumerate(state["queue"])]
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
        run.report(key, out.status, out.reason, match=out.match, detail=out.detail)
        run.ports.outcomes.record(run.ports.run_id, posting_key(run.found[key]), OutcomeRecord(
            out.status, out.reason, out.detail or None, run.ports.versions(), key
        ))  # fmt: skip

    async def _score(self, index: int, key: str, posting: ProviderPosting) -> Scored:
        try:
            jd = await self._description(posting)
            model = await self._requirements(key, posting, jd)
        except LLMUnavailable:
            raise
        except (DomainError, ValueError, OSError) as exc:
            self.run.failed(exc, key)
            raise _Ruled(error_code(exc), status="failed") from None
        facts = self.run.facts
        match = match_job(model, facts.evidence, facts.background)
        self.run.ports.save(key, "match.json", match.model_dump(mode="json"))
        if match.reason is not None:
            raise _Ruled(match.reason, match.detail, match=match)
        return Scored(index, posting, posting_key(posting), key, jd, model, match)

    async def _description(self, posting: ProviderPosting) -> str:
        country = posting_country(posting.facts)
        if country is not None and country not in self.run.facts.countries:
            raise _Ruled("form:COUNTRY_NOT_ANSWERED")  # its form asks what the owner has not said for that country
        text = await resolve_jd(posting, self.run.ports.describe)
        if text == "jd_unavailable":  # the board did not answer: tried again on a later run
            raise _Ruled(text, status="failed")
        if is_skip(text):
            raise _Ruled(text)
        return text

    async def _requirements(self, key: str, posting: ProviderPosting, jd: str) -> JobModel:
        """What the posting asks for: ruled out in code where possible, else read by the model, or from the cache."""
        ports, facts = self.run.ports, posting.facts
        ports.save(key, "jd.json", {"title": facts.title, "company": facts.company, "text": jd})
        chunks = ports.chunk(jd)
        if (reason := prescreen(chunks, self.run.facts.skills, self.run.facts.background)) is not None:
            raise _Ruled(reason)
        digest = ports.cache_key(chunks)
        async with self.reading[digest]:  # the same job in another city waits for this answer
            model = ports.cache.get(digest, ports.cache_version)
            if model is None:
                try:
                    model = await in_thread(lambda: asyncio.run(ports.extractor.extract(chunks)))
                except ExtractionInvalid as exc:
                    self.run.failed(exc, key)
                    raise _Ruled("extraction_invalid", exc.code) from None
                ports.cache.put(digest, ports.cache_version, model)  # before this posting's own facts are added
        return with_posting_facts(model, facts, jd)
