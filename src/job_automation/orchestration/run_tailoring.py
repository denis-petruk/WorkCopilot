"""The tailoring ports the run graph drives; bootstrap and the benchmark compose them here."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from job_automation.jobs.application.pipeline import (
    TailoredPosting,
)
from job_automation.jobs.domain.models import Job
from job_automation.shared.llm_trace import run_trace_fields
from job_automation.tailoring.application.files import (
    LetterRenderer,
    ResumeRenderer,
    document_files,
    writer_raw_files,
)
from job_automation.tailoring.application.service import TailoringService
from job_automation.tailoring.domain.documents import hard_flags
from job_automation.tailoring.ports import Kind


def gated_tailor(
    service: TailoringService,
    *,
    render_resume: ResumeRenderer,
    render_letter: LetterRenderer,
    trace: Callable[[dict[str, Any]], None] | None = None,
    prompt_version: str | None = None,
) -> Callable[[Job], Awaitable[TailoredPosting]]:
    """The run loop's tailor step: the document checks, the posting's files (PDFs render before any write), writer_raw.

    Shared by bootstrap and the run benchmark (one composition, no private copy).
    """

    async def tailor(job: Job) -> TailoredPosting:
        result = await service.gated(job)
        files: dict[str, str | bytes] = {}
        if "not_printable" not in result.hard:
            files.update(
                document_files(result.pair, job, render_resume=render_resume, render_letter=render_letter, today=None)
            )
        files.update(writer_raw_files(result.raw))
        if result.raw is None and trace is not None:  # cache hit: no model call, still one row (keys only, no PII)
            trace({
                "ts": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
                "trace_id": uuid.uuid4().hex,
                "event": "tailor.cache_hit",
                "workflow": "tailoring",
                "node": "tailor",
                "trace_meta": {"node": "tailor"},
                **({"prompt_version": prompt_version} if prompt_version else {}),
                **run_trace_fields(),  # node and run_id from the graph's run context (ids only)
            })
        return TailoredPosting(
            files, result.resume_flags, result.letter_flags, result.outcome,
            hard_flags((*result.resume_flags, *result.letter_flags)), result.gate_calls, pair=result.pair,
        )  # fmt: skip

    return tailor


def owner_revise(
    service: TailoringService,
    *,
    target: Callable[[], tuple[Kind, tuple[str, ...]]],
    render_resume: ResumeRenderer,
    render_letter: LetterRenderer,
) -> Callable[[Job, str], Awaitable[TailoredPosting]]:
    """The user's revise at the document review: one targeted call on the chosen document.

    The feedback is built here from the document's flags; the user's free text never reaches the writer.
    Outcome policy: always "revised"; the revised pair's hard flags are re-shown at the next document review.
    """

    async def revise(job: Job, key: str) -> TailoredPosting:
        kind, flags = target()
        feedback = "Fix these issues: " + ", ".join(flags) if flags else "Tighten the wording; keep every fact."
        pair = await service.rewrite_outdated(job) or await service.revise(job, kind, feedback)
        files = dict(document_files(pair, job, render_resume=render_resume, render_letter=render_letter, today=None))
        both = (*pair.resume.flags, *pair.letter.flags)
        return TailoredPosting(
            files, pair.resume.flags, pair.letter.flags, "revised", hard_flags(both), 1, pair=pair
        )

    return revise
