"""Fill the form, hand it to the owner at Submit, and record how the job ended."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from langgraph.types import interrupt

from job_automation.orchestration.run_context import RunContext, ends_this_job
from job_automation.orchestration.run_edges import UNCONFIRMED, RunState
from job_automation.shared.llm_trace import run_trace

_WHY: Final[Mapping[str, str]] = {
    "OWNER_SKIPPED": "You skipped it, so it won’t come up again.",
    "NOT_SUBMITTED": "Not sent. It won’t come up again.",
    "REPEAT_APPLICATION": "Skipped. You’ve already applied to this one, or may have.",
    "docs:unsupported_work": "Skipped. It couldn’t write this one without making things up.",
    "docs:letter_length": "Skipped. The letter kept coming out the wrong length.",
    "docs:run:pdf_failed:too_long": "Skipped. The résumé or letter didn’t fit on the page.",
    "docs:": "Skipped. The résumé or letter didn’t come out right.",
    "form:ACCOUNT_REQUIRED": "Skipped. The site wants you to sign in first.",
    "form:CAPTCHA_BLOCKED": "Skipped. The site checks for humans before it shows the form.",
    "form:": "Skipped. The form couldn’t be filled in.",
}


def plain_reason(reason: str) -> str:
    """Why a job ended, for the owner."""
    return _WHY.get(reason) or _WHY[reason.partition(":")[0] + ":"]


class FormNodes:
    def __init__(self, run: RunContext) -> None:
        self.run = run

    @ends_this_job("fill", "form")
    async def fill(self, state: RunState) -> dict[str, Any]:
        """Open the form in Chrome and fill it up to Submit with the documents the owner approved."""
        run, ports, key = self.run, self.run.ports, state["ranked"][0]
        item, job, documents = run.scored[key], run.job, run.documents
        assert job is not None and documents is not None
        run.say("form", "Filling in the form.", item)
        # written again from memory: what is uploaded is what the owner read, whatever happened to the folder
        paths = {name: str(ports.save(key, name, data)) for name, data in documents.files.items()}
        run.page = page = await run.form.enter_async_context(ports.open_form(job.apply_page))
        with run_trace("form_fill", ports.run_id, {}):
            still_empty = await ports.fill_form(
                page, job, documents.pair, paths["resume.pdf"], paths.get("letter.pdf", "")
            )
        await page.arm_confirmation()  # before the owner can click
        # from here on it may have been sent: a crash or a stop never offers the posting again
        run.persist(item, "parked", UNCONFIRMED)
        run.handed_over = item
        run.say("waiting", "The form is filled in. Check it and press Submit yourself.", item)
        return {"still_empty": list(still_empty)}

    async def hand_over(self, state: RunState) -> dict[str, Any]:
        """Stop two. Nothing here clicks: only the owner sends an application."""
        self.run.step = "hand_over"
        sent = interrupt({"stop": "submit", "job": state["ranked"][0], "still_empty": state["still_empty"]})
        return {"outcome": ("applied", "OWNER_SUBMITTED") if sent is True else ("parked", "NOT_SUBMITTED")}

    async def record(self, state: RunState) -> dict[str, Any]:
        """Store how the job ended, close its window and move on."""
        run, (key, *rest) = self.run, state["ranked"]
        assert state["outcome"] is not None
        item, (status, reason) = run.scored[key], state["outcome"]
        run.persist(item, status, reason)
        run.report(key, status, reason, match=item.match)
        if status == "applied":
            run.say("submitted", "You sent it.", item)
        else:
            run.say("skipped", plain_reason(reason), item)
        await run.close_form()
        if run.ports.room() <= 0:
            rest = []  # today's limit
        return {"ranked": rest, "answer": None, "rewrites": 0, "still_empty": [], "outcome": None}
