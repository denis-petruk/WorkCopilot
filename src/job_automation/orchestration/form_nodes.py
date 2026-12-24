"""Fill the form, hand it to the owner at Submit, and record how the job ended."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from langgraph.types import interrupt

from job_automation.orchestration.run_context import RunContext
from job_automation.orchestration.run_edges import UNCONFIRMED, RunState

_WHY: Final[Mapping[str, str]] = {
    "OWNER_SKIPPED": "You skipped it, so it won’t come up again.",
    "NOT_SUBMITTED": "Not sent. It won’t come up again.",
    "REPEAT_APPLICATION": "Skipped. You’ve already applied to this one, or may have.",
    "docs:not_printable": "Skipped. The résumé or letter has a character the PDF can’t show.",
    "docs:too_long": "Skipped. The résumé or letter wouldn’t fit on one page.",
    "docs:letter_length": "Skipped. It couldn’t write a letter that stayed true to your résumé.",
    "docs:": "Skipped. The résumé or letter didn’t come out right.",
    "form:ACCOUNT_REQUIRED": "Skipped. The site wants you to sign in first.",
    "form:CAPTCHA_BLOCKED": "Skipped. The site checks for humans before it shows the form.",
    "form:": "Skipped. The form couldn’t be filled in.",
}


def plain_reason(reason: str) -> str:
    """Why a job ended, for the owner."""
    return _WHY.get(reason) or _WHY[reason.partition(":")[0] + ":"]


async def fill(run: RunContext, state: RunState) -> dict[str, Any]:
    """Fill the form up to Submit in a Chrome without a window, with the documents the owner approved."""
    item = run.jobs[state["ranked"][0]]
    run.say("form", "Filling in the form.", item)
    recheck = await run.fill_form(item, visible=False)
    # from here on it may have been sent: a crash or a stop never offers the posting again
    run.persist(item, "parked", UNCONFIRMED)
    run.handed_over = item
    run.say("waiting", "The form is filled in.", item)
    return {"recheck": recheck}

async def hand_over(run: RunContext, state: RunState) -> dict[str, Any]:
    """Stop two: the owner sends the application, or auto submit does when they turned it on."""
    sent = interrupt({"stop": "submit", "job": state["ranked"][0], "recheck": state["recheck"]})
    by = "AUTO_SUBMITTED" if run.sent_for_owner else "OWNER_SUBMITTED"
    return {"outcome": ("applied", by) if sent is True else ("parked", "NOT_SUBMITTED")}

async def record(run: RunContext, state: RunState) -> dict[str, Any]:
    """Store how the job ended, close its window and move on."""
    key, *rest = state["ranked"]
    assert state["outcome"] is not None
    item, (status, reason) = run.jobs[key], state["outcome"]
    run.persist(item, status, reason)
    run.statuses.append(status)
    if status == "applied":
        run.say("submitted", "Sent for you." if run.sent_for_owner else "You sent it.", item)
    else:
        run.say("skipped", plain_reason(reason), item)
    await run.close_form()
    if run.ports.room() <= 0:
        rest = []  # today's limit
    return {"ranked": rest, "recheck": [], "outcome": None}
