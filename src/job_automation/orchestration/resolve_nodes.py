"""Resolve nodes: offer parked postings and finish the ones the owner picks."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from langgraph.types import interrupt

from job_automation.orchestration.run_artifacts import (
    ArtifactMismatch,
)
from job_automation.orchestration.run_context import (
    RunContext,
    folder_key,
)
from job_automation.orchestration.run_edges import (
    OutcomeRecord,
    RunState,
    sanitize_label,
)
from job_automation.orchestration.run_resume import earlier_kept
from job_automation.resolve.domain.models import Parked

if TYPE_CHECKING:
    from job_automation.jobs.domain.models import Job
    from job_automation.tailoring.domain.documents import DocumentPair


class ResolveNodes:
    """Reopening parked postings."""

    def __init__(self, run: RunContext) -> None:
        self.run = run

    def resolve(self, state: RunState) -> dict[str, Any]:
        run, ports = self.run, self.run.ports
        assert ports.resolver is not None and ports.outcomes is not None
        if state["resolve_mode"] == "select":
            return self._select(state)
        if state["last_decision"] == "missing_fact" and run.job is not None and run.pair is not None:
            return self._ask(state, run.job, run.pair)
        return self._load(state, list(state["resolve_queue"]))

    def _select(self, state: RunState) -> dict[str, Any]:
        """Offer the parked postings; close the ones the owner lists and queue the ones to finish."""
        resolver, store = self.run.ports.resolver, self.run.ports.outcomes
        assert resolver is not None and store is not None
        listed: list[Any] = []
        for entry in resolver.pending(store.parked()):
            listed.append(
                {
                    "job_key": entry["job_key"],
                    "employer": sanitize_label(entry["employer"]),
                    "reasons": [sanitize_label(r) for r in entry["reasons"]],
                    "resumable": bool(entry["resumable"]),  # documents are recorded, in this or an earlier run
                }
            )
        decision = interrupt({"kind": "resolve_select", "parked": listed})  # first: resume re-runs this
        if not isinstance(decision, dict):  # EOF or an unknown value: nothing is closed, nothing is resumed
            return {"resolve_mode": "done", "resolve_queue": [], "current": None, "last_decision": decision}
        finish = {str(k) for k in decision.get("finish", [])}
        names = {e["job_key"] for e in listed}
        closing = {str(k) for k in decision.get("close", [])} & names  # only an explicit close list
        for name in sorted(closing):
            resolver.close(name)
        queue = [e["job_key"] for e in listed if e["job_key"] in finish and e["resumable"]]
        return self._load(state, queue)

    def _ask(self, state: RunState, job: Job, pair: DocumentPair) -> dict[str, Any]:
        """Ask for the facts the form revealed as missing."""
        run, resolver = self.run, self.run.ports.resolver
        assert resolver is not None
        hold = getattr(resolver, "hold", None)
        if hold is not None:
            hold(Parked(job, pair, tuple(run.missing)))  # the service looks the keys up in what it holds
        questions = resolver.questions([job.job_id])
        interrupt(
            {
                "kind": "resolve_ask",
                "questions": [
                    {
                        "id": sanitize_label(q["id"]),
                        "scope": sanitize_label(q["scope"]),
                        "label": sanitize_label(q["label"]),
                        "choices": [sanitize_label(c) for c in q["choices"]],
                    }
                    for q in questions
                ],
            }
        )  # the driver saved the answers; resume carries ids only, never answers
        return {"last_decision": "answered", "resolve_rounds": state.get("resolve_rounds", 0) + 1}

    def _rebuild(self, queue: list[str]) -> ArtifactMismatch | None:
        """Rebuild an earlier run's postings from their folders and recorded documents."""
        run, ports = self.run, self.run.ports
        store = ports.outcomes
        assert store is not None
        records = {r.job_key: r for r in store.parked()}
        mismatched: ArtifactMismatch | None = None
        for name in queue:
            record = records.get(name)
            if name not in run.kept and record is not None and record.resumable and ports.earlier is not None:
                try:
                    run.kept[name] = earlier_kept(ports, run.session, name, record.documents)
                except ArtifactMismatch as exc:  # this posting fails; the rest of the queue goes on
                    failed = OutcomeRecord("failed", exc.code, None, run.stamp(), (), folder_key(name))
                    store.record(ports.run_id, name, failed)
                    mismatched = exc
                    continue
                run.earlier[run.kept[name][0].key] = name
        return mismatched

    def _load(self, state: RunState, queue: list[str]) -> dict[str, Any]:
        """Reopen the next queued parked posting with its recorded documents; no writer, no model call."""
        run, ports = self.run, self.run.ports
        store = ports.outcomes
        assert store is not None
        mismatched = self._rebuild(queue)
        queue = [name for name in queue if name in run.kept]
        if not queue and mismatched is not None:
            raise mismatched  # nothing left to resolve: stop with the error, the failed posting is already recorded
        if not queue:
            if ports.on_posting is not None:
                ports.on_posting(None, None)
            return {"resolve_mode": "done", "resolve_queue": [], "current": None, "last_decision": None}
        item, job, pair, files, revisions = run.kept[queue[0]]
        run.reset_posting()
        run.activate(item, job, pair)
        run.files, run.revisions, run.stopped = dict(files), dict(revisions), "after_form"
        refs = run.doc_refs(item.key)
        known = store.latest().get(item.identity)
        if known is not None and known.docs and list(known.docs) != refs:
            raise ArtifactMismatch(f"recorded documents differ from the kept ones for {item.key}")
        reason = known.reason if known is not None and known.reason else ""
        gate_parked = reason.startswith("DOCS:")
        return {
            "resolve_queue": queue,
            "resolve_mode": "ask_current",
            "current": item.key,
            "gate": "parked" if gate_parked else "passed",
            "hard_flags": [f for f in reason.removeprefix("DOCS:").split(",") if f] if gate_parked else [],
            "docs": {**state["docs"], item.key: refs},
            "cursor": None,
            "review_rounds": 0,
            "doc_revisions": 0,
            "resolve_rounds": 0,
            "last_decision": None,
        }
