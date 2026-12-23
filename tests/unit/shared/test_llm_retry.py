"""A rate limit or outage is waited out once, then surfaces as a typed transient error."""

from __future__ import annotations

import asyncio
import time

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
def test_a_busy_provider_gets_one_retry_and_then_gives_up(
    failures: int, retry_after: float | None, waits: list[float], calls: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    monkeypatch.setattr(llm_retry, "_sleep", sleep)
    inner = _Flaky(failures, retry_after)
    port = llm_retry.RetryingLLMPort(inner)
    if failures >= calls:
        with pytest.raises(LLMUnavailable):
            asyncio.run(port.invoke(_request(), _Out))
    else:
        asyncio.run(port.invoke(_request(), _Out))
    assert inner.calls == calls and slept == waits
    assert issubclass(LLMUnavailable, LLMError)


def test_requests_keep_the_pace_and_a_busy_provider_holds_everybody_back(monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[float] = []

    class _Clocked(_Flaky):
        async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
            started.append(round(clock[0], 1))
            return await super().invoke(request, schema)

    clock = [100.0]

    async def sleep(seconds: float) -> None:
        clock[0] += seconds

    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(llm_retry, "_wait_turn", sleep)
    monkeypatch.setattr(llm_retry, "_sleep", sleep)
    monkeypatch.setattr(llm_retry, "_PACE", llm_retry._Pace())
    for port in (_Clocked(0), _Clocked(0), _Clocked(1, 30.0), _Clocked(0)):  # each role has its own port
        asyncio.run(llm_retry.RetryingLLMPort(port).invoke(_request(), _Out))
    assert started == [100.0, 101.6, 103.2, 133.2, 134.8]
    assert 60 / llm_retry.GAP_S < 40
