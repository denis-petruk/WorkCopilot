"""Document nodes: tailor the résumé and letter, then wait for the owner's review."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from langgraph.types import interrupt

from job_automation.forms.ports import PageError
from job_automation.jobs.application.pipeline import (
    FormOutcome,
    TailoredPosting,
    tailoring_job,
)
from job_automation.orchestration.run_context import (
    RunContext,
    park_reason,
    posting_state,
    report_failure,
)
from job_automation.orchestration.run_edges import (
    MAX_REVISIONS,
    RunState,
    sanitize_label,
)
from job_automation.shared.errors import DomainError
from job_automation.shared.llm_trace import RUN_TRACE, RUN_TRACE_KEYS


class DocumentNodes:
    """Writing and reviewing the documents."""

    def __init__(self, run: RunContext) -> None:
        self.run = run

    def tailor(self, state: RunState) -> dict[str, Any]:
        run, ports = self.run, self.run.ports
        item = next(r for r in run.ranked if r.key == state["current"])
        run.active, run.key = item, item.key
        run.reset_posting()
        key = item.key
        run.job = job = tailoring_job(item.posting, item.jd, item.model)
        run.step, run.calls = "tailor", run.calls + 1
        async def traced() -> Any:
            token = RUN_TRACE.set(("tailor", ports.run_id))  # the writer's trace rows read node and run_id here
            meta: dict[str, str | bool | int] = {"form_site_kind": run.site_kinds.get(key, "unknown")}
            if ports.max_postings is not None:
                meta["posting_ordinal"] = item.index + 1  # discovery order, independent of rank
            keys = RUN_TRACE_KEYS.set(meta)
            try:
                return await ports.tailor(job)
            finally:
                RUN_TRACE_KEYS.reset(keys)
                RUN_TRACE.reset(token)

        gated: TailoredPosting | None = None
        try:
            tailored = run.call(traced)
        except (DomainError, ValueError, PageError) as exc:
            if (reason := park_reason(exc, "tailor", run, ports)) is None:
                raise  # run-level: _execute reports it and stops the run
            report_failure(ports, run, exc)  # the same diary issue as a run-ending failure, once
            run.step_park, run.parked, run.stopped = reason, True, "after_tailoring"  # parked: no files are written
            route = "parked"
        else:
            gated = tailored if isinstance(tailored, TailoredPosting) else None
            files: Mapping[str, str | bytes] = tailored.files if isinstance(tailored, TailoredPosting) else tailored
            if ports.max_postings is not None and (
                gated is None or (gated.gate != "parked" and not files.get("resume.pdf"))
            ):
                raise ValueError("run:unverified_documents")
            run.calls += gated.gate_calls if gated else 0
            if ports.max_postings is not None:
                allowed = {"resume.txt", "resume.pdf", "letter.txt", "letter.pdf"}
                files = {name: data for name, data in files.items() if name in allowed}
            for name, data in files.items():
                ports.write(key, name, data)
                run.documents.append(f"{key}/{name}")
            run.gated = gated
            run.files, run.pair = dict(files), gated.pair if gated else None
            run.parked = gated is not None and gated.gate == "parked"
            run.step, run.stopped = "tailored", "after_tailoring"
            # A provisional draft goes straight to record, never through a form or document interrupt.
            route = "parked" if ports.provisional else "proceed"
            if gated is not None and run.parked:  # no browser, no record for a parked posting
                if ports.max_postings is None:
                    run.form = FormOutcome("parked", tuple(f"DOCS:{flag}" for flag in gated.hard))
                    run.step, run.stopped = "form", "after_form"
                route = "parked"
        entry = posting_state(key, item.identity, item.posting.facts.company, route)
        known = state["postings"].get(key)
        postings = {key: entry}
        if ports.read is not None:  # durable run: the scored postings keep their artifact refs for a restart
            entry["artifacts"] = known["artifacts"] if known is not None else {}
            postings = {**state["postings"], key: entry}
        return {
            "postings": postings,
            "calls": run.calls,
            "gate": gated.gate if gated else None,
            "hard_flags": list(gated.hard) if gated else [],
            "docs": {**state["docs"], key: run.doc_refs(key)},
            "cursor": None,
            "review_rounds": 0,
            "doc_revisions": 0,
            "last_decision": None,
        }

    def doc_review(self, state: RunState) -> dict[str, Any]:
        run, ports = self.run, self.run.ports
        key = state["current"] or run.key
        employer = state["postings"][key]["employer"] if key in state["postings"] else ""
        decision = interrupt(  # first: nothing before it has a side effect, because a resume runs this node again
            {
                "kind": "doc_review",
                "job_key": key,
                "employer": sanitize_label(employer),
                "gate": state["gate"] or "passed",
                "flags": [sanitize_label(f) for f in state["hard_flags"]],
                "hints": [],
                "documents": run.doc_refs(key),
                "revisions_used": state["doc_revisions"],
            }
        )
        update: dict[str, Any] = {"last_decision": decision if isinstance(decision, str) else None}
        if decision == "skip":  # the owner does not want this posting: recorded, never offered again
            run.skipped_form = "OWNER_SKIPPED"
        if decision == "revise":
            update["doc_revisions"] = state["doc_revisions"] + 1
            if ports.revise is not None and run.job is not None and state["doc_revisions"] < MAX_REVISIONS:
                revise_port, job = ports.revise, run.job
                run.calls += 1
                revised = run.call(lambda: revise_port(job, key))
                run.take_files(key, revised, revised=True)
                update.update(
                    calls=run.calls,
                    gate=revised.gate,
                    hard_flags=list(revised.hard),
                    docs={**state["docs"], key: run.doc_refs(key)},
                )
        return update
