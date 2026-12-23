"""Write the résumé and letter, and stop for the owner to approve them."""

from __future__ import annotations

import asyncio
from typing import Any

from langgraph.types import interrupt

from job_automation.jobs.application.pipeline import tailoring_job
from job_automation.orchestration.run_context import RunContext, ends_this_job
from job_automation.orchestration.run_edges import RunState
from job_automation.shared.threads import in_thread


@ends_this_job("docs")
async def write(run: RunContext, state: RunState) -> dict[str, Any]:
    """Both documents for the best posting left."""
    item = run.scored[state["ranked"][0]]
    run.documents = None
    if run.sent_before(item):
        return {"outcome": ("skipped", "REPEAT_APPLICATION")}
    run.job = job = tailoring_job(item.posting, item.jd, item.model)
    run.say("posting", "Writing your résumé and letter.", item)
    run.documents = documents = await in_thread(lambda: asyncio.run(run.ports.write(job)))
    if documents.refused:
        return {"outcome": ("skipped", f"docs:{documents.refused[0]}")}
    run.say("documents", "The résumé and letter are ready for you to read.", item)
    return {}


async def approve(run: RunContext, state: RunState) -> dict[str, Any]:
    """Stop one. A resume runs this node again from the top, so nothing may happen before the interrupt."""
    if interrupt({"stop": "approve", "job": state["ranked"][0]}) is True:
        return {}
    return {"outcome": ("skipped", "OWNER_SKIPPED")}  # anything that is not a yes sends nothing
