"""A rate limit or outage is waited out a bounded number of times, then surfaces as a typed transient error."""

from __future__ import annotations

import asyncio

import httpx
import pytest
from pydantic import BaseModel, SecretStr

from job_automation.infrastructure.llm.http_chat import NvidiaLLMAdapter
from job_automation.shared import llm_retry
from job_automation.shared.ids import RequestId
from job_automation.shared.llm import (
    LLMError,
    LLMMessage,
    LLMPriority,
    LLMRequest,
    LLMResult,
    LLMUnavailable,
    UsageSnapshot,
)


class _Out(BaseModel):
    ok: bool


class _Settings:  # only what the adapter reads
    llm_timeout_s = 5.0
    ollama_num_predict = 64
    ollama_temperature = 0.0
    writer_temperature = 0.0
    nvidia_base_url = "https://example.test/v1"
    nvidia_model = "example/model"
    nvidia_writer_model = nvidia_extract_model = ""
    groq_base_url = groq_model = ""

    nvidia_api_key = groq_api_key = SecretStr("synthetic-key")


def _request() -> LLMRequest:
    return LLMRequest(
        request_id=RequestId("r"), schema_name="_Out", model_role="MODEL_EXTRACT", priority=LLMPriority.TAILORING,
        messages=(LLMMessage(role="user", content="synthetic"),), max_tokens=16, context_limit=1024, timeout_s=5,
    )


@pytest.mark.parametrize(("status", "header", "expected"), [(429, "7", 7.0), (503, None, None)])
def test_429_and_5xx_are_typed_with_retry_after(status: int, header: str | None, expected: float | None) -> None:
    headers = {} if header is None else {"Retry-After": header}
    adapter = NvidiaLLMAdapter(
        _Settings(), "MODEL_EXTRACT",
        async_transport=httpx.MockTransport(lambda _: httpx.Response(status, headers=headers)),
    )
    with pytest.raises(LLMUnavailable) as caught:
        asyncio.run(adapter.invoke(_request(), _Out))
    assert caught.value.retry_after == expected


class _Flaky:
    def __init__(self, failures: int, retry_after: float | None = None) -> None:
        self.failures, self.retry_after, self.calls = failures, retry_after, 0

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        self.calls += 1
        if self.calls <= self.failures:
            raise LLMUnavailable("synthetic 429", retry_after=self.retry_after)
        return LLMResult(request_id=RequestId("r"), parsed=_Out(ok=True), model_name="m", usage=UsageSnapshot(calls=1))


def _waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    monkeypatch.setattr(llm_retry, "_async_sleep", sleep)
    return waits


def test_retry_waits_as_told_and_then_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    waits, inner = _waits(monkeypatch), _Flaky(2, retry_after=3.0)
    asyncio.run(llm_retry.RetryingLLMPort(inner).invoke(_request(), _Out))
    assert waits == [3.0, 3.0] and inner.calls == 3


@pytest.mark.parametrize(("retry_after", "calls"), [(None, 4), (3600.0, 1)])
def test_retry_is_bounded_and_counted(
    monkeypatch: pytest.MonkeyPatch, retry_after: float | None, calls: int
) -> None:
    waits, inner, before = _waits(monkeypatch), _Flaky(99, retry_after), llm_retry.give_ups()
    with pytest.raises(LLMUnavailable):
        asyncio.run(llm_retry.RetryingLLMPort(inner).invoke(_request(), _Out))
    assert inner.calls == calls and len(waits) == calls - 1 and llm_retry.give_ups() == before + 1
    assert issubclass(LLMUnavailable, LLMError)
