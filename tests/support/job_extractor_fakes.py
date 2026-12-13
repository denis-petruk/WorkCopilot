"""Shared test helpers extracted from the former test_job_model_extractor."""

from __future__ import annotations

from pydantic import BaseModel, ValidationError

from job_automation.jobs.ports import JobChunks
from job_automation.shared.llm import (
    LLMRequest,
    LLMResult,
    LLMSchemaError,
    UsageSnapshot,
)

LONG = "- Must have " + "hands-on experience operating synthetic payment ledgers at scale " * 14


CHUNKS = JobChunks(
    about_company="Who we are\nExample Payments builds synthetic billing tools.",
    requirements="Requirements\n" + LONG + "\n- 3+ years of Python",
    keywords="Python",
)


class _Port:
    def __init__(self, payload: object = None, error: Exception | None = None) -> None:
        self.payload, self.error, self.requests = payload, error, list[LLMRequest]()
        self.schemas = list[type[BaseModel]]()

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        self.requests.append(request)
        self.schemas.append(schema)
        if self.error is not None:
            raise self.error
        try:
            parsed = schema.model_validate(self.payload)
        except ValidationError as exc:
            raise LLMSchemaError("schema") from exc
        usage = UsageSnapshot(calls=1, prompt_tokens=12, completion_tokens=8)
        return LLMResult(request_id=request.request_id, parsed=parsed, model_name="fake", usage=usage)


def payload(**overrides: object) -> dict[str, object]:
    values: dict[str, object] = {
        "required_skills": [{"name": "Python", "min_years": 3}],
    }
    return values | overrides
