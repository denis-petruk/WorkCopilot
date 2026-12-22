"""Form nodes: fill, stop for a CAPTCHA, and hand the filled form to the owner."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from typing import Any
from urllib.parse import urlparse

from langgraph.types import interrupt

from job_automation.candidate.domain.privacy import redact_hard_pii
from job_automation.forms.ports import PageError
from job_automation.jobs.application.pipeline import (
    FormOutcome,
)
from job_automation.jobs.domain.sites import form_site
from job_automation.orchestration.run_context import (
    CAPTCHA_SECONDS,
    MAX_ROUNDS,
    RunContext,
    park_reason,
    report_failure,
    utc_in,
)
from job_automation.orchestration.run_edges import (
    RunState,
    sanitize_label,
)
from job_automation.shared.errors import DomainError
from job_automation.shared.llm_trace import RUN_TRACE, RUN_TRACE_KEYS
from job_automation.tailoring.domain.documents import without_contact_header


class FormNodes:
    """Filling the form and handing it to the owner."""

    def __init__(self, run: RunContext) -> None:
        self.run = run

    def _no_submit(self, state: RunState) -> bool:
        # A resumed run may tighten a saved policy, never relax it.
        return self.run.ports.no_submit or state.get("no_submit", False)

    def handoff(self) -> dict[str, Any]:
        """The filled form is the owner's: only their own click submits it; nothing here clicks."""
        run, ports = self.run, self.run.ports
        run.form, run.stopped = FormOutcome("cancelled", ("NO_SUBMIT",)), "after_form"
        if ports.on_form_ready is None:
            return {"last_decision": "cancel"}
        if ports.owner_submits and ports.outcomes is not None and run.active is not None:
            # written before the owner can click: a crash from here on never offers the posting again
            run.persist(run.active, "parked", ("SUBMIT_UNCONFIRMED",))
            run.reserved = True  # from here on no error may record it as something that is retried
        answer = ports.on_form_ready()
        if answer == "submitted":
            run.form = FormOutcome("applied", ("OWNER_SUBMITTED",))
            return {"last_decision": "applied"}
        if answer == "not_submitted":
            run.form = FormOutcome("parked", ("NOT_SUBMITTED",))
        elif answer == "stop":  # stopping is neither answer: the owner is asked next time
            run.form = FormOutcome("parked", ("SUBMIT_UNCONFIRMED",))
        return {"last_decision": "eof" if answer == "stop" else "cancel"}

    def form(self, state: RunState) -> dict[str, Any]:
        run, ports = self.run, self.run.ports
        if ports.form is None or run.job is None:
            return {"last_decision": None}
        run.step = "form"
        form_port, job, key = ports.form, run.job, run.key
        if self._no_submit(state):  # the legacy callback cannot separate filling from submission
            run.form = FormOutcome("cancelled", ("NO_SUBMIT",))
        else:
            run.form = run.call(lambda: form_port(job, key))
        run.stopped = "after_form"
        if run.form.status == "cancelled":  # a cancelled posting is offered again on the next run
            run.count("cancelled")
            run.settle("cancelled" if ports.outcomes is not None else None)
        return {"last_decision": run.form.status}

    def form_fill(self, state: RunState) -> dict[str, Any]:
        run, ports, session = self.run, self.run.ports, self.run.session
        steps, job, pair, key = ports.form_steps, run.job, run.pair, state["current"] or run.key
        if run.already_applied():  # an old thread never fills a posting another run applied
            return {"last_decision": "applied"}
        if steps is None or job is None or pair is None:
            raise ValueError("the form step needs the reviewed document pair")
        run.verify_documents(state, key)
        run.step = "form"
        page = session.page(key) or session.open_page(key, job.apply_page)
        run.landed[key] = form_site(job.apply_page).label()  # the page the form step opened
        recheck = state["last_decision"] == "changes"
        resume_path, letter_path = run.path(key, "resume") or "", run.path(key, "letter")
        redacted_resume, _ = redact_hard_pii(without_contact_header(pair.resume.text))
        cursor = run.cursor

        async def _fill_traced() -> Any:
            token = RUN_TRACE.set(("form_fill", ports.run_id))
            meta: dict[str, str | bool | int] = {"form_site_kind": run.site_kinds.get(key, "unknown")}
            if ports.max_postings is not None and run.active is not None:
                meta["posting_ordinal"] = run.active.index + 1  # the same ordinal as extract and tailor
            keys_tok = RUN_TRACE_KEYS.set(meta)
            try:
                return await steps.fill(
                    page,
                    job,
                    pair,
                    cursor,
                    resume_path=resume_path,
                    letter_path=letter_path,
                    recheck=recheck,
                    resume_context=redacted_resume,
                )
            finally:
                RUN_TRACE_KEYS.reset(keys_tok)
                RUN_TRACE.reset(token)

        try:
            step = run.call(_fill_traced)
        except (DomainError, ValueError, PageError) as exc:
            if (reason := park_reason(exc, "form_fill", run, ports)) is None:
                raise  # run-level: _execute reports it and stops the run
            report_failure(ports, run, exc)  # the same diary issue as a run-ending failure, once
            # the next posting has its own key, so the session opens its own page (never this half-filled one)
            run.form, run.stopped = FormOutcome("parked", (reason,)), "after_form"
            return {"last_decision": "parked"}
        run.cursor = live = step.cursor
        decision: str = step.status
        if step.status == "captcha":
            run.cursor = live = replace(live, captcha_deadline=utc_in(CAPTCHA_SECONDS))
        elif step.status in ("parked", "skipped", "blocked"):
            code = step.reasons[0].split(":")[0] if step.reasons else step.status
            reasons = step.reasons if step.status == "parked" else (f"{step.status}:{code}",)
            if code in ("cookie_blocked", "stuck_no_progress"):
                reasons = (f"form:{code}",)
            missing = [r.partition(":")[2] for r in step.reasons if r.startswith("MISSING:")]
            if (
                step.status == "parked"
                and missing
                and state["resolve_mode"] == "ask_current"
                and state.get("resolve_rounds", 0) < MAX_ROUNDS
            ):  # a newly revealed missing fact is asked while resolving (<= 3 rounds), then refilled
                run.missing, decision = missing, "missing_fact"
            else:
                run.form, run.stopped = FormOutcome("parked", reasons), "after_form"
                if step.status != "parked":
                    run.skipped_form = f"form:{step.status}:{code}"  # skipped, re-evaluated on a profile change
        return {
            "cursor": {
                "page_index": live.page_index,
                "filled_pages": list(live.filled_pages),
                "phase": live.phase,
                "captcha_deadline": live.captcha_deadline,
            },
            "last_decision": decision,
            "review_rounds": state["review_rounds"] + (1 if recheck else 0),
        }

    def captcha(self, state: RunState) -> dict[str, Any]:
        run = self.run
        cursor = state["cursor"]
        key = state["current"] or run.key
        host = urlparse(run.job.apply_page).hostname if run.job is not None else ""
        decision = interrupt(
            {
                "kind": "captcha",
                "job_key": key,
                "host": sanitize_label(host or ""),
                "page_index": cursor["page_index"] if cursor else 0,
                "deadline": (cursor["captcha_deadline"] if cursor else None) or "",
            }
        )
        return {"last_decision": decision if isinstance(decision, str) else None}

    def final_review(self, state: RunState) -> dict[str, Any]:
        run = self.run
        cursor = state["cursor"]
        if self._no_submit(state):  # cancel before prompting for submission
            return self.handoff()
        decision = interrupt(
            {
                "kind": "final_review",
                "job_key": state["current"] or run.key,
                "pages": len(cursor["filled_pages"]) if cursor else 0,
                "unresolved_labels": [],
                "round": state["review_rounds"],
            }
        )
        return {"last_decision": decision if isinstance(decision, str) else None}

    def submit(self, state: RunState) -> dict[str, Any]:
        run, ports, session = self.run, self.run.ports, self.run.session
        steps, cursor, key = ports.form_steps, run.cursor, state["current"] or run.key
        page = session.page(key)
        if run.already_applied():
            return {"last_decision": "applied"}
        if steps is None or cursor is None or page is None:
            raise ValueError("submit needs an open form page")
        run.stopped = "after_form"
        if self._no_submit(state):  # automatic mode must stop before reserving a submission too
            return self.handoff()
        if state["last_decision"] != "submit" and cursor.phase != "submitting":  # defence in depth
            run.form = FormOutcome("parked", ("NOT_AUTHORIZED",))
            return {"last_decision": "blocked"}
        idem = hashlib.sha256(f"{ports.run_id}|{key}|submit".encode()).hexdigest()
        ledger = ports.submit_ledger or run.ledger
        if not ledger.reserve(idem, ports.run_id, key):  # reserved before the click : never click twice
            run.form = FormOutcome("parked", ("SUBMIT_UNCONFIRMED",))
            return {"last_decision": "unconfirmed"}
        run.reserved = True
        approved = replace(cursor, phase="submitting") if state["last_decision"] == "submit" else cursor
        done = run.call(lambda: steps.submit(page, approved))
        if done.status == "applied":
            run.form = FormOutcome("applied")
        else:
            reasons = ("SUBMIT_UNCONFIRMED",) if done.status == "unconfirmed" else done.reasons or (done.status,)
            run.form = FormOutcome("parked", tuple(reasons))
        return {"last_decision": done.status}
