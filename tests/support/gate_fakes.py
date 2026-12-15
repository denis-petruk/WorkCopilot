"""Fake LLM responses for the A10-R30 document gate (stage 30): clean, long, gap, revisions, raising."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from job_automation.benchmarks.tailor import build_candidate
from job_automation.infrastructure.llm.tailoring import LLMTailoringWriter
from job_automation.infrastructure.storage.document_repo import FileDocumentRepository
from job_automation.shared.llm import LLMError, LLMRequest, LLMResult, LLMSchemaError, UsageSnapshot
from job_automation.shared.llm_counting import CountingLLMPort
from job_automation.tailoring.application.service import TailoringService
from tests.support.tailoring_fakes import _CASE, _FACT, _payload

COMPANY = "Example Corp"
GAP_SENTENCE = (
    "While my experience is primarily in software development rather than dedicated business intelligence, "
    "I learn quickly."
)
_FILLER = "I enjoy building dependable software for real users every day"


def letter(words: int = 250, extra: str = "") -> str:
    """Four paragraphs naming the company in the first and last; padded to exactly ``words`` words."""
    heads = [f"I would like to join {COMPANY}.", "My work is steady and careful.", "I value clear teamwork.",
             f"I would welcome a conversation with {COMPANY}."]  # fmt: skip
    paras = [h for h in heads]
    if extra:
        paras[1] = f"{paras[1]} {extra}"
    used = sum(len(p.split()) for p in paras)
    pad = words - used
    fill = _FILLER.split()
    chunks = []
    while pad > 0:
        n = min(pad, len(fill))
        chunks.append(" ".join(fill[:n]) + ".")
        pad -= n
    for i, chunk in enumerate(chunks):
        paras[1 + i % 2] += " " + chunk
    return "\n\n".join([paras[0], paras[1], paras[2], paras[3]])


def _draft(letter_text: str, summary: str = "Backend developer.") -> dict[str, Any]:
    payload = _payload(_FACT)
    payload["letter"] = letter_text
    payload["resume"]["summary"] = summary
    return payload


def clean_draft() -> dict[str, Any]:
    return _draft(letter())


def long_letter_draft() -> dict[str, Any]:
    """A 330-word letter: letter_length (hard)."""
    return _draft(letter(330))


def gap_letter_draft() -> dict[str, Any]:
    return _draft(letter(250, GAP_SENTENCE))


def resume_hard_draft() -> dict[str, Any]:
    """Clean letter; the resume summary names an employer absent from the candidate facts."""
    return _draft(letter(), "Previously I worked at Globex Industries.")


def soft_draft() -> dict[str, Any]:
    """Clean letter plus a banned phrase: a soft flag only."""
    return _draft(letter(250, "I am passionate about quality."))


def clean_revision() -> dict[str, Any]:
    return _draft(letter())


def clean_resume_revision() -> dict[str, Any]:
    """A resume-kind revision: the payload is the bare resume object."""
    resume: dict[str, Any] = _payload(_FACT)["resume"]
    return resume


def flagged_revision() -> dict[str, Any]:
    return _draft(letter(250, GAP_SENTENCE))


RAISING = LLMError("tailoring:revise_failed")


class GateLLM:
    """Pops one scripted response per call: a payload dict (validated against the caller's schema) or an error."""

    def __init__(self, *responses: dict[str, Any] | Exception) -> None:
        self.responses = list(responses)

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        try:
            parsed = schema.model_validate(item)
        except ValidationError as exc:
            raise LLMSchemaError("tailoring:invalid_output") from exc
        return LLMResult(
            request_id=request.request_id, parsed=parsed, model_name="scripted",
            usage=UsageSnapshot(calls=1, prompt_tokens=1, completion_tokens=1),
        )  # fmt: skip


def expected_degree_draft(extra: str) -> dict[str, Any]:
    """Clean draft whose letter carries ``extra`` (a sentence about the expected MSc)."""
    return _draft(letter(250, extra))


def gate_service(
    tmp_path: Path, *responses: dict[str, Any] | Exception, msc: bool = False
) -> tuple[TailoringService, CountingLLMPort]:
    llm = CountingLLMPort(GateLLM(*responses), record_requests=True)
    data = json.loads(json.dumps(_CASE["candidate"]))
    if msc:
        data["education"].append({
            "education_id": "edu-2", "institution": "Harbor College", "program": "Computer Science",
            "credential": "MSc", "end_date": "2027-06", "end_date_status": "expected",
        })  # fmt: skip
    candidate = build_candidate(data)
    service = TailoringService(
        port=LLMTailoringWriter(llm), repository=FileDocumentRepository(tmp_path / "data"),
        candidate=lambda: candidate, today=lambda: date(2026, 12, 12),
    )  # fmt: skip
    return service, llm
