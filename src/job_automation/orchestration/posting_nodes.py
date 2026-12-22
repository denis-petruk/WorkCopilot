"""Search and screening nodes: read a page, score each posting, rank the eligible ones."""

from __future__ import annotations

import hashlib
import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from job_automation.forms.ports import PageError
from job_automation.jobs.application.pipeline import (
    PostingOutcome,
    Scored,
    is_skip,
    posting_key,
    precheck,
    precheck_route,
    prescreen,
    rank,
    resolve_jd,
    with_posting_facts,
)
from job_automation.jobs.domain.models import JobModel, JobSourceKey, MatchResult, ProviderPosting, SkipReason
from job_automation.jobs.domain.policies import PROVISIONAL_DRAFT, match_job
from job_automation.jobs.domain.sites import form_site
from job_automation.jobs.ports import PostingScratch
from job_automation.orchestration.run_artifacts import (
    json_ref,
)
from job_automation.orchestration.run_context import (
    RunContext,
    bounded_key,
    park_reason,
    posting_state,
    report_failure,
    resolve_opens,
)
from job_automation.orchestration.run_edges import (
    ArtifactRef,
    OutcomeRecord,
    RunState,
)
from job_automation.shared.errors import DomainError, ExtractionInvalid, error_text
from job_automation.shared.llm_trace import RUN_TRACE, RUN_TRACE_KEYS


@dataclass
class _Screening:
    """What is known about the posting being scored."""

    index: int
    posting: ProviderPosting
    identity: str
    key: str
    stamp: Any
    reason: str | None = None
    detail: str = ""
    jd: str = ""
    screened: bool = False  # ruled out by the code prescreen, so no model call was made
    model: JobModel | None = None
    match: MatchResult | None = None
    artifacts: dict[str, ArtifactRef] = field(default_factory=dict)  # what a restart reloads (durable runs only)


class PostingNodes:
    """Nodes that turn search pages into ranked postings."""

    def __init__(self, run: RunContext) -> None:
        self.run = run

    def fetch_page(self, state: RunState) -> dict[str, Any]:
        run, ports, batches = self.run, self.run.ports, self.run.batches
        run.begin()
        assert run.pages is not None
        pages = run.pages
        while True:  # an empty page has nothing to score: the next one is read at once
            try:
                page = run.call(pages.__anext__)
            except StopAsyncIteration:
                run.stopped = "request_cap" if batches.capped else "no_postings"
                run.loop_stop = "requests_exhausted" if batches.capped else "no_more_results"
                # a fresh search (offset 0) that returned nothing; a resumed run does not search again
                run.nothing_left = not batches.capped and state["page_offset"] == 0
                if resolve_opens(run, state):  # the pages are spent; parked postings are still offered
                    return {"resolve_mode": "select", "requests_used": batches.requests}
                return {"stopped": run.stopped, "requests_used": batches.requests}
            except (DomainError, ValueError, OSError) as exc:  # the search failed; fail closed
                run.stopped, run.error = "error", error_text(exc)
                run.loop_stop = "error"
                return {"stopped": run.stopped, "error": run.error, "requests_used": batches.requests}
            if page:
                break
        if ports.max_postings is not None:
            # A board returns its public list in one response. Admit unique source IDs before any scoring.
            cohort: dict[JobSourceKey, ProviderPosting] = {}
            for posting in page:
                cohort.setdefault(posting.alias.source, posting)
                if len(cohort) == ports.max_postings:
                    break
            page = tuple(cohort.values())
        run.page = page
        keys = ([bounded_key(p) for p in page] if ports.max_postings is not None else
                [hashlib.sha256(posting_key(p).encode()).hexdigest()[:12] for p in page])
        update: dict[str, Any] = {
            "batch": keys,
            "batch_index": 0,
            "ranked": [],
            "requests_used": batches.requests,
            "page_offset": state["page_offset"] + len(page),
        }
        if ports.read is not None:  # durable run: the page is stored, so a restart needs no new search
            name, dump = f"batch-{batches.requests}.json", [p.model_dump(mode="json") for p in page]
            ports.write("", name, dump)
            update["batch_ref"] = json_ref(name, dump)
        return update

    def score_posting(self, state: RunState) -> dict[str, Any]:
        run, ports = self.run, self.run.ports
        try:
            return self._score(state)
        except (DomainError, ValueError, OSError, PageError) as exc:
            report_failure(ports, run, exc, run.key)  # names the scored posting; _execute's report is then a no-op
            if (reason := park_reason(exc, "score_posting", run, ports)) is not None:  # park it, go on
                run.outcomes.append(PostingOutcome(key=run.key, last_step=run.step, status="parked", reason=reason))
                return {"batch_index": state["batch_index"] + 1, "calls": run.calls}
            if ports.max_postings is not None:
                run.outcomes.append(
                    PostingOutcome(key=run.key, last_step=run.step, status="failed", reason="scoring_failed")
                )
            raise

    def _score(self, state: RunState) -> dict[str, Any]:
        """One posting: rule it out as early and as cheaply as possible, else keep it for ranking."""
        run = self.run
        index = state["batch_index"]
        posting = run.page[index]
        key = run.key = state["batch"][index]
        run.step = "precheck"
        site = form_site(posting.apply_url)  # once per posting, from the URL only (no calls)
        run.sites[key], run.site_kinds[key] = site.label(), site.kind
        run.screened += 1
        if key in run.screened_keys:
            run.duplicates += 1
            run.duplicate_keys.add(key)
        run.screened_keys.add(key)
        found = _Screening(index, posting, posting_key(posting), key, run.stamp())
        next_posting = {"batch_index": index + 1, "calls": run.calls}
        if self._settled_before(found):
            return next_posting
        if found.reason is None and state.get("form_sites") is not None and site.kind not in (
            state.get("form_sites") or []
        ):
            run.site_filtered += 1  # report only, before any description fetch or model call; never persisted
            run.outcomes.append(PostingOutcome(key=key, last_step="precheck", status="site_filtered"))
            return next_posting
        if found.reason is None and not self._describe(found):
            return next_posting
        if found.reason is None:
            self._extract(found)
        if found.reason is None and found.model is not None:
            self._match(found)
        return self._keep(state, found) or self._skip(state, found)

    def _settled_before(self, found: _Screening) -> bool:
        """Recorded or repeated postings stop here; otherwise the cheap precheck sets the reason, if any."""
        run, ports = self.run, self.run.ports
        posting, identity, key = found.posting, found.identity, found.key
        store, stamp = ports.outcomes, found.stamp
        if store is None:
            found.reason = precheck(posting, run.batch_seen, ports.seen([identity]), ports.applied)
            return False
        routed = precheck_route(posting, run.batch_seen, store.latest(), ports.applied, stamp)
        if routed.route in ("applied", "parked", "duplicate"):
            original = routed.original_reason
            kept = original if original is not None and is_skip(original) else "duplicate"
            skip = {"applied": "applied", "parked": original or "parked", "duplicate": kept}[routed.route]
            run.outcomes.append(
                PostingOutcome(
                    key=key,
                    last_step="precheck",
                    reason=skip,
                    detail=f"{skip}; previously recorded" if routed.route != "applied" else "",
                    status="skipped" if routed.route == "duplicate" else routed.route,
                    original_reason=original,
                )
            )
            return True
        return False

    def _describe(self, found: _Screening) -> bool:
        """Fetch the description; ``False`` when it is unavailable now and the next run retries."""
        run, ports = self.run, self.run.ports
        posting, identity, key, stamp, store = (
            found.posting, found.identity, found.key, found.stamp, ports.outcomes
        )  # fmt: skip
        run.step = "jd"
        text = run.call(lambda: resolve_jd(posting, ports.jd_page, ports.locate_jd, ports.describe))
        if text == "jd_unavailable":  # a transient fetch failure, recorded failed so the next run retries
            run.outcomes.append(PostingOutcome(key=key, last_step="jd", status="failed", reason=text))
            if store is not None and not ports.provisional:  # unrecorded (legacy) also means retried
                store.record(ports.run_id, identity, OutcomeRecord("failed", text, None, stamp, (), key))
            return False
        found.reason = text if is_skip(text) else None
        found.jd = text
        return True

    def _extract(self, found: _Screening) -> None:
        """Store the description, prescreen it in code, then ask the model (or the cache) for the job's facts."""
        run, ports = self.run, self.run.ports
        index, posting, key, jd, artifacts = found.index, found.posting, found.key, found.jd, found.artifacts
        reason: SkipReason | None = None
        detail, model = "", None
        facts = posting.facts
        jd_file = {"title": facts.title, "company": facts.company, "text": jd}
        ports.write(key, "jd.json", jd_file)
        artifacts["jd.json"] = json_ref("jd.json", jd_file)
        chunks = ports.chunk(jd)
        ports.write(key, "chunks.json", chunks.model_dump())
        run.step = "extract"
        reason = prescreen(chunks, run.profile, run.background) if run.profile else None
        found.screened = reason is not None
        cache = ports.cache if reason is None else None
        digest = ""
        if cache is not None:
            digest = ports.cache_input_digest(chunks) if ports.cache_input_digest else (
                hashlib.sha256(jd.encode()).hexdigest()
            )
        cached = cache.get(digest, ports.prompt_version) if cache is not None else None
        if reason is None and cached is None:
            run.calls += 1
            try:
                token = RUN_TRACE.set(("extract", ports.run_id))
                ordinal = {} if ports.max_postings is None else {"posting_ordinal": index + 1}
                trace_keys = RUN_TRACE_KEYS.set(ordinal)
                try:
                    model = run.call(lambda: ports.extractor.extract(chunks))
                finally:
                    RUN_TRACE_KEYS.reset(trace_keys)
                    RUN_TRACE.reset(token)
                # Cache extraction only, before binding each posting's facts or candidate authorization.
                if cache is not None:
                    cache.put(digest, ports.prompt_version, model)
            except ExtractionInvalid as exc:
                reason, detail = "extraction_invalid", exc.code
                if exc.raw and ports.max_postings is None:
                    ports.write(key, "extract_raw.txt", exc.raw)
        elif cached is not None:
            model = cached
        if reason is None and model is not None:
            had_countries = bool(model.countries)
            model = with_posting_facts(model, facts)
            if not had_countries and model.countries and ports.trace is not None:  # a row without personal data
                try:
                    ports.trace({
                        "ts": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
                        "trace_id": uuid.uuid4().hex,
                        "event": "country_inherited",
                        "workflow": "run",
                        "node": "extract",
                        "run_id": ports.run_id,
                    })
                except Exception:
                    run.trace_dropped += 1
                    logging.getLogger(__name__).warning("Trace writes dropped: %d", run.trace_dropped)
        found.reason, found.detail, found.model = reason, detail, model

    def _match(self, found: _Screening) -> None:
        """Match the job's facts against the profile, in code."""
        run, ports = self.run, self.run.ports
        key, model, artifacts = found.key, found.model, found.artifacts
        assert model is not None
        job_file = model.model_dump(mode="json")
        ports.write(key, "job.json", job_file)
        artifacts["job.json"] = json_ref("job.json", job_file)
        run.step, run.evidence = "match", run.evidence or ports.evidence()
        if ports.provisional:
            match = match_job(model, run.evidence, run.background, draft_country=ports.query.country_code)
        else:
            match = match_job(model, run.evidence, run.background)
        match_file = match.model_dump(mode="json")
        ports.write(key, "match.json", match_file)
        artifacts["match.json"] = json_ref("match.json", match_file)
        found.match, found.reason = match, match.reason

    def _keep(self, state: RunState, found: _Screening) -> dict[str, Any] | None:
        """An eligible posting (or a provisional draft) joins the ranking."""
        run, ports, session = self.run, self.run.ports, self.run.session
        index, posting, identity, key, jd = found.index, found.posting, found.identity, found.key, found.jd
        model, match, reason, artifacts = found.model, found.match, found.reason, found.artifacts
        update: dict[str, Any] = {"batch_index": index + 1, "calls": run.calls}
        draft = ports.provisional and match is not None and match.detail == PROVISIONAL_DRAFT
        if (draft or reason is None) and model is not None and match is not None:
            if not draft:
                run.eligible += 1
            session.keep(key, PostingScratch(index, posting, identity, jd, model, match))
            update["ranked"] = [*state["ranked"], key]
            if ports.read is not None:
                route = match.reason if draft and match.reason is not None else "proceed"
                entry = posting_state(key, identity, posting.facts.company, route)
                entry["artifacts"] = artifacts
                update["postings"] = {**state["postings"], key: entry}
            return update
        return None

    def _skip(self, state: RunState, found: _Screening) -> dict[str, Any]:
        """A posting ruled out: reported and, unless the search is provisional, recorded."""
        run, ports = self.run, self.run.ports
        index, posting, identity, key = found.index, found.posting, found.identity, found.key
        match, reason, detail, screened = found.match, found.reason, found.detail, found.screened
        store, stamp = ports.outcomes, found.stamp
        update: dict[str, Any] = {"batch_index": index + 1, "calls": run.calls}
        detail = detail or (match.detail if match else "") or (reason or "skipped")
        run.outcomes.append(
            PostingOutcome(
                key=key,
                last_step=run.step,
                reason=reason,
                detail=detail,
                status="skipped" if store or ports.max_postings is not None else None,
                matched=len(match.matched) if match else 0,
                missing=len(match.missing) if match else 0,
                prescreen=screened,
            )
        )
        if ports.provisional:
            return update  # No candidate history, resolve queue, or replayable state for a provisional search.
        if store is not None:
            store.record(
                ports.run_id, identity, OutcomeRecord("skipped", reason, detail or None, stamp, (), key)
            )
        elif ports.record is not None:
            ports.record(identity, posting.apply_url, "skipped", reason, ports.run_id)
        return update

    def rank(self, state: RunState) -> dict[str, Any]:
        run, ports, session = self.run, self.run.ports, self.run.session
        scored: list[Scored] = []
        for key in state["ranked"]:
            kept = session.scratch(key)
            if kept is not None:
                scored.append(Scored(kept.index, kept.posting, kept.identity, key, kept.jd, kept.model, kept.match))
        run.ranked = rank(scored, ports.rank_scheme)
        return {"ranked": [r.key for r in run.ranked], "current": run.ranked[0].key}
