"""A rate limit or outage is waited out once, then surfaces as a typed transient error."""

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


@pytest.mark.parametrize(
    ("failures", "retry_after", "waits", "calls"),
    [(1, 3.0, [3.0], 2), (1, None, [15.0], 2), (99, None, [15.0], 2), (99, 3600.0, [], 1)],
    ids=["as_told", "unnamed", "still_busy", "too_long"],
)
def test_a_busy_provider_gets_one_retry_and_a_give_up_is_counted(
    failures: int, retry_after: float | None, waits: list[float], calls: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    monkeypatch.setattr(llm_retry, "_async_sleep", sleep)
    inner, before = _Flaky(failures, retry_after), llm_retry.give_ups()
    port = llm_retry.RetryingLLMPort(inner)
    gave_up = failures >= calls
    if gave_up:
        with pytest.raises(LLMUnavailable):
            asyncio.run(port.invoke(_request(), _Out))
    else:
        asyncio.run(port.invoke(_request(), _Out))
    assert inner.calls == calls and slept == waits
    assert llm_retry.give_ups() == before + gave_up and issubclass(LLMUnavailable, LLMError)
