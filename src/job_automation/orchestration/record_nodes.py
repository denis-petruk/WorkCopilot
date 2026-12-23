"""Outcome nodes: record what happened to a posting, decide what runs next, close the run."""

from __future__ import annotations

from typing import Any

from job_automation.jobs.application.pipeline import (
    FormOutcome,
    OutcomeStatus,
    Scored,
)
from job_automation.orchestration.run_context import (
    RunContext,
    resolve_opens,
)
from job_automation.orchestration.run_edges import (
    OutcomeRow,
    RunState,
    loop_continues,
    loop_stop_reason,
)


def _undecided(state: RunState) -> FormOutcome:
    """The posting's outcome when an interrupt ended it without a form result (cancel, EOF, caps, deadline)."""
    decision, cursor = state["last_decision"], state["cursor"]
    if decision in ("revise", "changes"):
        return FormOutcome("parked", ("REVIEW_LIMIT",))
    if cursor is not None and cursor["phase"] == "captcha" and decision in ("done", "timeout"):
        return FormOutcome("parked", ("CAPTCHA_TIMEOUT",))
    return FormOutcome("cancelled")


class RecordNodes:
    """Recording outcomes and ending the run."""

    def __init__(self, run: RunContext) -> None:
        self.run = run

    def record(self, state: RunState) -> dict[str, Any]:
        """Settle the active posting: decide its outcome, persist it, and choose what comes next."""
        run = self.run
        item = run.active
        assert item is not None
        if state.get("interactive", False) and not run.parked:
            run.step, run.stopped = "form", "after_form"
            if run.form.status == "not_run":
                run.form = _undecided(state)
        status, reasons = run.verdict()
        run.count(status)
        resolving = state["resolve_mode"] == "ask_current"  # a parked posting being resolved: the loop is over
        update: dict[str, Any] = {} if resolving else {"tailored_count": state["tailored_count"] + 1}
        update.update(self._settle(item, status, reasons))
        run.active = None
        if resolving:
            ended = state["last_decision"] == "eof"
            rest = state["resolve_queue"][1:]
            update.update(resolve_queue=rest, current=None, last_decision="eof" if ended else "next")
            return update
        update.update(self._advance(state, item))
        return update

    def _settle(self, item: Scored, status: OutcomeStatus, reasons: tuple[str, ...]) -> dict[str, Any]:
        """Report the posting and, for a durable run, record its outcome."""
        run, ports = self.run, self.run.ports
        if ports.outcomes is not None and status == "parked" and run.job is not None:
            run.kept[item.identity] = (item, run.job, run.pair, dict(run.files), dict(run.revisions))
        if ports.outcomes is None:  # legacy path: a cancelled or gate-parked posting is not recorded
            run.settle(None)
            if run.form.status != "cancelled" and not run.parked and ports.record is not None:
                ports.record(item.identity, item.posting.apply_url, "tailored", None, ports.run_id)
        else:
            run.settle(status, reasons=reasons)
            if status != "cancelled":  # a cancelled posting is offered again on the next run
                return {"outcomes": [self._persist(item, status, reasons)]}
        return {}

    def _persist(self, item: Scored, status: OutcomeStatus, reasons: tuple[str, ...]) -> OutcomeRow:
        run = self.run
        if not run.applied_elsewhere:
            run.persist(item, status, reasons)
        return {
            "job_key": item.key,
            "outcome": status,
            "reasons": list(reasons),
            "original_reason": None,
            "step": run.step,
            "form_site": run.sites.get(item.key, ""),
            "form_site_landed": run.landed.get(item.key, ""),
        }

    def _advance(self, state: RunState, item: Scored) -> dict[str, Any]:
        """The next queued posting, the next page, the resolve phase, or the end of the loop."""
        run, max_requests = self.run, self.run.max_requests
        update: dict[str, Any] = {}
        rest = [k for k in state["ranked"] if k != item.key]
        update.update(ranked=rest, current=rest[0] if rest else None)
        cap, filled = state.get("run_max_postings", 1), state["tailored_count"] + 1  # a park still uses a slot
        requests_left, eof = max_requests - run.batches.requests, state["last_decision"] == "eof"
        update["requests_left"] = requests_left  # read by route_after_record
        more_queued = filled < cap and not eof and bool(rest)  # queued postings need no request
        loop_over = not (more_queued or loop_continues(filled, cap, requests_left, eof))
        if loop_over:  # the explicit cause the ranked loop ended
            stop = loop_stop_reason(filled=filled, cap=cap, requests_left=requests_left, eof=eof, error=False)
            if stop is not None:
                run.loop_stop = stop
        if loop_over and resolve_opens(run, state):
            update["resolve_mode"] = "select"  # parked postings, this run's and earlier ones, are offered
        return update

    def report(self, state: RunState) -> dict[str, Any]:
        return {"stopped": self.run.stopped}
