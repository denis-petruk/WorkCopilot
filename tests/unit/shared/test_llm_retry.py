"""A rate limit or outage is waited out a bounded number of times, then surfaces as a typed transient error."""

from __future__ import annotations

import asyncio

import pytest
from pydantic import BaseModel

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


def _request() -> LLMRequest:
    return LLMRequest(
        request_id=RequestId("r"), schema_name="_Out", model_role="MODEL_EXTRACT", priority=LLMPriority.TAILORING,
        messages=(LLMMessage(role="user", content="synthetic"),), max_tokens=16, context_limit=1024, timeout_s=5,
    )


class _Flaky:
    def __init__(self, failures: int, retry_after: float | None = None) -> None:
        self.failures, self.retry_after, self.calls = failures, retry_after, 0

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        self.calls += 1
        if self.calls <= self.failures:
            raise LLMUnavailable("synthetic 429", retry_after=self.retry_after)
        return LLMResult(request_id=RequestId("r"), parsed=_Out(ok=True), model_name="m", usage=UsageSnapshot(calls=1))


@pytest.mark.parametrize(("failures", "retry_after", "calls"), [(2, 3.0, 3), (99, None, 4), (99, 3600.0, 1)])
def test_retry_waits_as_told_and_is_bounded_and_counted(
    failures: int, retry_after: float | None, calls: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    monkeypatch.setattr(llm_retry, "_async_sleep", sleep)
    inner, before = _Flaky(failures, retry_after), llm_retry.give_ups()
    port = llm_retry.RetryingLLMPort(inner)
    if failures < calls:
        asyncio.run(port.invoke(_request(), _Out))
        assert waits == [retry_after] * failures
    else:
        with pytest.raises(LLMUnavailable):
            asyncio.run(port.invoke(_request(), _Out))
    assert inner.calls == calls and len(waits) == calls - 1
    assert llm_retry.give_ups() == before + (failures >= calls) and issubclass(LLMUnavailable, LLMError)
