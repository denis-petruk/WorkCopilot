"""Write the résumé and letter, and stop for the owner to approve them."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

from langgraph.types import interrupt

from job_automation.jobs.application.pipeline import tailoring_job
from job_automation.orchestration.run_context import RunContext, ends_this_job
from job_automation.orchestration.run_edges import MAX_REWRITES, RunState
from job_automation.orchestration.run_ports import Documents
from job_automation.shared.errors import DomainError
from job_automation.shared.llm import LLMUnavailable
from job_automation.shared.llm_trace import run_trace
from job_automation.shared.threads import in_thread
from job_automation.tailoring.ports import Kind

_KINDS: Mapping[str | None, Kind] = {"rewrite_resume": "resume", "rewrite_letter": "letter"}


class DocumentNodes:
    def __init__(self, run: RunContext) -> None:
        self.run = run

    @ends_this_job("write", "docs")
    async def write(self, state: RunState) -> dict[str, Any]:
        """Both documents for the best posting left, or one of them again when the owner asked."""
        run, writer, item = self.run, self.run.ports.writer, self.run.scored[state["ranked"][0]]
        kind = _KINDS.get(state["answer"])
        if kind is not None:
            run.documents = await self._again(kind, item.key)
            return {"answer": None, "rewrites": state["rewrites"] + 1}
        run.documents = None
        if run.sent_before(item):
            return {"outcome": ("skipped", "REPEAT_APPLICATION")}
        run.job = job = tailoring_job(item.posting, item.jd, item.model)
        run.say("posting", "Writing your résumé and letter.", item)
        with run_trace("tailor", run.ports.run_id, {}):
            run.documents = documents = await in_thread(lambda: asyncio.run(writer.write(job)))
        for name, data in documents.files.items():
            run.ports.save(item.key, name, data)
        if documents.refused:
            return {"outcome": ("skipped", f"docs:{documents.refused[0]}")}
        run.say("documents", "The résumé and letter are ready for you to read.", item)
        return {"answer": None}

    async def _again(self, kind: Kind, key: str) -> Documents:
        """The rewrite, or the version the owner already saw when it did not work."""
        run = self.run
        job, documents = run.job, run.documents
        assert job is not None and documents is not None
        try:
            with run_trace("tailor", run.ports.run_id, {}):
                return await in_thread(lambda: asyncio.run(run.ports.writer.rewrite(job, documents.pair, kind)))
        except LLMUnavailable:
            raise
        except (DomainError, ValueError) as exc:
            run.failed(exc, key)
            return documents

    async def approve(self, state: RunState) -> dict[str, Any]:
        """Stop one. A resume runs this node again from the top, so nothing may happen before the interrupt."""
        self.run.step = "approve"
        answer = interrupt({"stop": "approve", "job": state["ranked"][0],
                            "rewrites_left": MAX_REWRITES - state["rewrites"]})
        if answer == "approve" or (answer in _KINDS and state["rewrites"] < MAX_REWRITES):
            return {"answer": answer}
        return {"outcome": ("skipped", "OWNER_SKIPPED")}  # anything that is not a yes sends nothing
