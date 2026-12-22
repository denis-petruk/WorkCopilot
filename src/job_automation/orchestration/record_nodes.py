"""Outcome nodes: record what happened to a posting, decide what runs next, close the run."""

from __future__ import annotations

from typing import Any

from job_automation.jobs.application.pipeline import (
    NEXT_STEPS,
    FormOutcome,
    OutcomeStatus,
    Scored,
)
from job_automation.jobs.domain.policies import PROVISIONAL_DRAFT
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
        run, ports = self.run, self.run.ports
        item = run.active
        assert item is not None
        if state.get("interactive", False) and not run.parked:
            run.step, run.stopped = "form", "after_form"
            if run.form.status == "not_run":
                run.form = _undecided(state)
        status, reasons = run.verdict()
        if ports.max_postings is None:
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
        if not ports.provisional and ports.outcomes is not None and status == "parked" and run.job is not None:
            run.kept[item.identity] = (item, run.job, run.pair, dict(run.files), dict(run.revisions))
        if ports.max_postings is not None:
            self._settle_bounded(item, status, reasons)
        elif ports.provisional:
            run.next_step = "Provisional draft only. Confirm work authorization and sponsorship before any form."
            if run.parked:
                run.next_step += " Document checks also require review."
            run.settle("skipped", detail=PROVISIONAL_DRAFT)
        elif ports.outcomes is None:  # legacy path: a cancelled or gate-parked posting is not recorded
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

    def _settle_bounded(self, item: Scored, status: OutcomeStatus, reasons: tuple[str, ...]) -> None:
        """A bounded run reports the posting and persists nothing."""
        run, ports = self.run, self.run.ports
        if run.step_park is not None:  # tailoring failed for this posting
            run.settle("parked", reasons=(run.step_park,))
            run.next_step = "Tailoring failed for a posting; it was parked and the cohort went on. No form was opened."
            return
        assert run.gated is not None
        if run.parked:
            run.settle("parked", reasons=tuple(f"DOCS:{flag}" for flag in run.gated.hard))
        elif run.form.status == "not_run":
            run.settle("document_ready")
        else:  # the form stage ran; its outcome is the posting's verdict, never persisted
            run.settle(status, reasons=reasons, detail=",".join(reasons or run.form.reasons))  # keeps NO_SUBMIT
        if run.form.status == "not_run":
            run.next_step = "Review the document checks and files listed in report.json. No form was opened."
        elif "NO_SUBMIT" in run.form.reasons:
            run.next_step = NEXT_STEPS["after_form:no_submit"]
        else:
            run.next_step = NEXT_STEPS["after_form:parked"].format(run=ports.run_id, key=item.key)

    def _advance(self, state: RunState, item: Scored) -> dict[str, Any]:
        """The next queued posting, the next page, the resolve phase, or the end of the loop."""
        run, ports, max_requests = self.run, self.run.ports, self.run.max_requests
        update: dict[str, Any] = {}
        rest = [k for k in state["ranked"] if k != item.key]
        update.update(ranked=rest, current=rest[0] if rest else None)
        cap, filled = state.get("run_max_postings", 1), state["tailored_count"] + 1  # a park still uses a slot
        requests_left, eof = max_requests - run.batches.requests, state["last_decision"] == "eof"
        update["requests_left"] = requests_left  # read by route_after_record
        more_queued = filled < cap and not eof and bool(rest)  # queued postings need no request
        loop_over = not (more_queued or loop_continues(filled, cap, requests_left, eof))
        if ports.max_postings is not None and not rest:  # never refill an exhausted cohort
            update["stopped"] = run.stopped
            run.loop_stop = "quota_met" if filled == cap else "no_more_results"
            return update
        if loop_over:  # the explicit cause the ranked loop ended
            stop = loop_stop_reason(filled=filled, cap=cap, requests_left=requests_left, eof=eof, error=False)
            if stop is not None:
                run.loop_stop = stop
        if loop_over and resolve_opens(run, state):
            update["resolve_mode"] = "select"  # parked postings, this run's and earlier ones, are offered
        return update

    def report(self, state: RunState) -> dict[str, Any]:
        return {"stopped": self.run.stopped}
