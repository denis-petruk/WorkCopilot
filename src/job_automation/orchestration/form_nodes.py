"""Form nodes: fill, stop for a CAPTCHA, and hand the filled form to the owner."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import TYPE_CHECKING, Any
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
from job_automation.shared.llm_trace import run_trace
from job_automation.tailoring.domain.documents import without_contact_header

if TYPE_CHECKING:
    from job_automation.forms.application.service import FillStep
    from job_automation.forms.ports import PagePort
    from job_automation.jobs.domain.models import Job
    from job_automation.jobs.ports import FormStepPort
    from job_automation.tailoring.domain.documents import DocumentPair


class FormNodes:
    """Filling the form and handing it to the owner."""

    def __init__(self, run: RunContext) -> None:
        self.run = run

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
        """A run without the step-by-step form stage opens no form. The node name is kept for saved checkpoints."""
        return {"last_decision": None}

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
        fill = self._fill(steps, page, job, pair, key)
        try:
            step = run.call(fill)
        except (DomainError, ValueError, PageError) as exc:
            if (reason := park_reason(exc, "form_fill", run, ports)) is None:
                raise  # run-level: _execute reports it and stops the run
            report_failure(ports, run, exc)  # the same diary issue as a run-ending failure, once
            # the next posting has its own key, so the session opens its own page (never this half-filled one)
            run.form, run.stopped = FormOutcome("parked", (reason,)), "after_form"
            return {"last_decision": "parked"}
        return self._after_fill(state, step)

    def _fill(
        self, steps: FormStepPort, page: PagePort, job: Job, pair: DocumentPair, key: str
    ) -> Callable[[], Awaitable[FillStep]]:
        """One traced fill pass over the open page with the reviewed documents."""
        run, ports = self.run, self.run.ports
        resume_path, letter_path = run.path(key, "resume") or "", run.path(key, "letter")
        redacted_resume, _ = redact_hard_pii(without_contact_header(pair.resume.text))
        cursor = run.cursor

        async def _fill_traced() -> FillStep:
            meta: dict[str, str | bool | int] = {"form_site_kind": run.site_kinds.get(key, "unknown")}
            if ports.max_postings is not None and run.active is not None:
                meta["posting_ordinal"] = run.active.index + 1  # the same ordinal as extract and tailor
            with run_trace("form_fill", ports.run_id, meta):
                return await steps.fill(
                    page, job, pair, cursor,
                    resume_path=resume_path, letter_path=letter_path, resume_context=redacted_resume,
                )  # fmt: skip

        return _fill_traced

    def _after_fill(self, state: RunState, step: FillStep) -> dict[str, Any]:
        """Turn one fill pass into the graph's next decision."""
        run = self.run
        run.cursor = live = step.cursor
        decision: str = step.status
        if step.status == "captcha":
            run.cursor = live = replace(live, captcha_deadline=utc_in(CAPTCHA_SECONDS))
        elif step.status in ("parked", "skipped", "blocked"):
            decision = self._unfinished(state, step)
        return {
            "cursor": {
                "page_index": live.page_index,
                "filled_pages": list(live.filled_pages),
                "phase": live.phase,
                "captcha_deadline": live.captcha_deadline,
            },
            "last_decision": decision,
        }

    def _unfinished(self, state: RunState, step: FillStep) -> str:
        """The form could not be completed: ask for a missing fact while resolving, else settle the posting."""
        run = self.run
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
            run.missing = missing
            return "missing_fact"
        run.form, run.stopped = FormOutcome("parked", reasons), "after_form"
        if step.status != "parked":
            run.skipped_form = f"form:{step.status}:{code}"  # skipped, re-evaluated on a profile change
        return step.status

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
        """The filled form goes to the owner. No answer to a prompt can authorize a click."""
        return self.handoff()

    def submit(self, state: RunState) -> dict[str, Any]:
        """Reached when the form service asks for no review. There is no click here either."""
        run, key = self.run, state["current"] or self.run.key
        if run.already_applied():
            return {"last_decision": "applied"}
        if run.cursor is None or run.session.page(key) is None:
            raise ValueError("submit needs an open form page")
        return self.handoff()
