"""Call budget: one call when valid, at most two when invalid (S27-08)."""

from __future__ import annotations

import asyncio

import pytest
from pydantic import BaseModel, ValidationError

from job_automation.infrastructure.llm.job_inference import LLMJobModelExtractor
from job_automation.shared.errors import ExtractionInvalid
from job_automation.shared.llm import LLMRequest, LLMResult, LLMSchemaError, UsageSnapshot
from job_automation.shared.llm_trace import TracePublisher
from tests.support.job_extractor_fakes import CHUNKS, payload

BAD: dict[str, object] = {"not_a_field": 1}


class _Scripted:
    def __init__(self, *answers: dict[str, object]) -> None:
        self.answers, self.calls = list(answers), 0

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        answer = self.answers[min(self.calls, len(self.answers) - 1)]
        self.calls += 1
        try:
            parsed = schema.model_validate(answer)
        except ValidationError as exc:
            raise LLMSchemaError("schema") from exc
        usage = UsageSnapshot(calls=1, prompt_tokens=12, completion_tokens=8)
        return LLMResult(request_id=request.request_id, parsed=parsed, model_name="fake", usage=usage)


def test_one_call_when_valid() -> None:  # S27-08
    port = _Scripted(payload())
    asyncio.run(LLMJobModelExtractor(port).extract(CHUNKS))
    assert port.calls == 1


def test_at_most_two_when_invalid() -> None:  # S27-08
    retried = _Scripted(BAD, payload())
    asyncio.run(LLMJobModelExtractor(retried).extract(CHUNKS))
    assert retried.calls == 2
    failing = _Scripted(BAD, BAD, payload())
    with pytest.raises(ExtractionInvalid):
        asyncio.run(LLMJobModelExtractor(failing).extract(CHUNKS))
    assert failing.calls == 2


def test_post_processing_runs_once_per_answer(monkeypatch: pytest.MonkeyPatch) -> None:  # R2-8
    from job_automation.infrastructure.llm import job_inference

    real, calls = job_inference._post_processed, []

    def spy(*args: object) -> object:
        calls.append(1)
        return real(*args)  # type: ignore[arg-type]

    monkeypatch.setattr(job_inference, "_post_processed", spy)
    extractor = LLMJobModelExtractor(_Scripted(payload()), trace_publisher=TracePublisher(lambda _event: None))
    asyncio.run(extractor.extract(CHUNKS))
    assert len(calls) == 1
