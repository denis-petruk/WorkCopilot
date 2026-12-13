"""Shared test helpers extracted from the former test_tailoring_v3."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from job_automation.benchmarks.tailor import CASES_ROOT, build_candidate, build_job
from job_automation.infrastructure.llm.tailoring import LLMTailoringWriter
from job_automation.infrastructure.storage.document_repo import FileDocumentRepository
from job_automation.shared.llm import LLMRequest, LLMResult, LLMSchemaError, UsageSnapshot
from job_automation.shared.llm_counting import CountingLLMPort
from job_automation.tailoring.application.service import TailoringService

_CASE: dict[str, Any] = json.loads((CASES_ROOT / "tuning" / "cases-v1.json").read_text(encoding="utf-8"))["cases"][0]


_LETTER = "Paragraph one.\n\nParagraph two.\n\nParagraph three.\n\nParagraph four."


class _Scripted:
    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        try:
            parsed = schema.model_validate(self.payload)
        except ValidationError as exc:
            raise LLMSchemaError("tailoring:invalid_output") from exc
        return LLMResult(
            request_id=request.request_id, parsed=parsed, model_name="scripted",
            usage=UsageSnapshot(calls=1, prompt_tokens=1, completion_tokens=1),
        )  # fmt: skip

    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload


def _payload(bullet: Any) -> dict[str, Any]:
    return {"resume": {"summary": "Backend developer.", "positions": [{"position_id": "pos-api", "bullets": [bullet]}]},
            "letter": _LETTER}  # fmt: skip


_DAY = date(2026, 12, 12)


_FACT = {"fact_id": "f1", "text": "Built a REST API in Python"}


def _job(extra: str = "", terms: tuple[str, ...] = ()) -> Any:
    base = _CASE["job"]
    spec = {**base, "description": base["description"] + extra, "terms": [*base["terms"], *terms]}
    return build_job("job-0", spec)


def _service(
    tmp_path: Path, payload: dict[str, Any], *, msc: bool = False, day: date = _DAY
) -> tuple[TailoringService, CountingLLMPort]:
    llm = CountingLLMPort(_Scripted(payload), record_requests=True)
    data = json.loads(json.dumps(_CASE["candidate"]))
    if msc:
        data["education"].append({
            "education_id": "edu-2", "institution": "Harbor College", "program": "Computer Science",
            "credential": "MSc", "end_date": "2027-06", "end_date_status": "expected",
        })  # fmt: skip
    candidate = build_candidate(data)
    service = TailoringService(
        port=LLMTailoringWriter(llm), repository=FileDocumentRepository(tmp_path / "data"),
        candidate=lambda: candidate, today=lambda: day,
    )  # fmt: skip
    return service, llm


def _with_letter(letter: str, summary: str = "Backend developer.") -> dict[str, Any]:
    payload = _payload(_FACT)
    payload["letter"] = letter
    payload["resume"]["summary"] = summary
    return payload
