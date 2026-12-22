"""The run report."""

from __future__ import annotations

from collections.abc import Sequence

from job_automation.jobs.application.pipeline import (
    NEXT_STEPS,
    PipelinePorts,
    PostingOutcome,
    RunCounts,
    RunReport,
    Step,
    dedupe_postings,
)
from job_automation.jobs.ports import SearchStats
from job_automation.orchestration.run_context import STEP_PARKS, RunContext, bounded_key


def search_stats_of(ports: PipelinePorts) -> SearchStats:
    """The search port's counts; an empty count when the run has no such port."""
    return ports.search_stats() if ports.search_stats is not None else SearchStats()


def _next_key(run: RunContext) -> str:
    """Which of the standing next steps applies when the run set none of its own."""
    if run.stopped == "after_form":
        return "after_form:no_submit" if "NO_SUBMIT" in run.form.reasons else f"after_form:{run.form.status}"
    return "nothing_left" if run.nothing_left and run.stopped == "no_postings" else run.stopped


def _cohort(run: RunContext, postings: Sequence[PostingOutcome]) -> tuple[PostingOutcome, ...]:
    """A bounded run reports its cohort in public discovery order (the trace ordinal, not rank or completion)."""
    by_key = {p.key: p for p in postings}
    reason = "not_processed_after_error" if run.stopped == "error" else "not_processed"
    for key in (bounded_key(posting) for posting in run.page):
        if key not in by_key:
            step: Step = "match" if key in run.screened_keys else "search"
            by_key[key] = PostingOutcome(key=key, last_step=step, status="skipped", reason=reason)
    return tuple(by_key[bounded_key(posting)] for posting in run.page)


def _counts(run: RunContext, postings: Sequence[PostingOutcome]) -> RunCounts:
    bounded = run.ports.max_postings is not None
    tailored = sum(p.status in ("document_ready", "parked", "cancelled") and p.key in run.handled for p in postings)
    cancelled = sum(p.status == "cancelled" for p in postings)
    return RunCounts(
        screened=run.screened,
        site_filtered=run.site_filtered,
        eligible=run.eligible,
        tailored=tailored if bounded else len(run.handled),
        parked=sum(p.status == "parked" for p in postings),
        cancelled=cancelled if bounded else run.tally.get("cancelled", 0),
        applied=run.tally.get("applied", 0),
        duplicates=run.duplicates,
    )


def build_report(run: RunContext, requests: int) -> RunReport:
    """The report of a run, also one that failed: built from its progress, never from graph state."""
    postings = dedupe_postings((*run.outcomes, *run.outranked()))
    if run.ports.max_postings is not None:
        postings = _cohort(run, postings)
    next_step = run.next_step or NEXT_STEPS[_next_key(run)].format(run=run.ports.run_id, key=run.key)
    return RunReport(
        run_id=run.ports.run_id,
        last_step=run.step,
        stopped=run.stopped,
        form_status=run.form.status,
        form_reasons=run.form.reasons,
        error=run.error,
        postings=tuple(
            p.model_copy(
                update={"form_site": run.sites.get(p.key, ""), "form_site_landed": run.landed.get(p.key, "")}
            )
            for p in postings
        ),
        documents=tuple(run.documents),
        jobspy_requests=requests,
        nothing_left=run.nothing_left,
        model_calls=run.ports.dispatched_calls() - run.base_calls if run.ports.dispatched_calls else run.calls,
        loop_stop=run.loop_stop,
        search=search_stats_of(run.ports),
        counts=_counts(run, postings),
        next_step=_with_step_parks(run.ports, next_step, postings),
    )


def _with_step_parks(ports: PipelinePorts, text: str, postings: Sequence[PostingOutcome]) -> str:
    """Bounded runs name each posting parked after a step failure (hashed keys only, no posting text)."""
    parks = [f"{p.key} ({p.reason})" for p in postings if p.status == "parked" and p.reason in STEP_PARKS]
    if ports.max_postings is None or not parks:
        return text
    return f"{text} Parked after a step failure, the cohort went on: {', '.join(parks)}."
