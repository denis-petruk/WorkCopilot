"""Bounded retry-with-wait around a model port for transient provider failures.

It wraps the serialising port from outside, so the inference slot is free while it waits.
"""

from __future__ import annotations

import asyncio
import time
from typing import cast

from pydantic import BaseModel

from job_automation.shared.llm import (
    LLMPort,
    LLMRequest,
    LLMResult,
    LLMToolPort,
    LLMToolRequest,
    LLMToolResponse,
    LLMUnavailable,
)

BACKOFF = (5.0, 15.0, 45.0)  # one retry per entry when the provider names no wait
MAX_WAIT_S = 120.0  # a longer asked-for wait is not slept through here: the run pauses instead

_async_sleep = asyncio.sleep  # module names so tests use a fake clock
_sleep = time.sleep
_give_ups = 0


def give_ups() -> int:
    """How often the retries ran out in this process: a caller that swallows the error can still see the outage."""
    return _give_ups


def _wait(exc: LLMUnavailable, attempt: int) -> float:
    """Seconds before retry ``attempt``; re-raises ``exc`` when there is no retry left."""
    global _give_ups
    if attempt < len(BACKOFF):
        wait = BACKOFF[attempt] if exc.retry_after is None else exc.retry_after
        if wait <= MAX_WAIT_S:
            return wait
    _give_ups += 1
    raise exc


class RetryingLLMPort(LLMPort, LLMToolPort):
    def __init__(self, inner: LLMPort | LLMToolPort) -> None:
        self._inner = inner

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        attempt = 0
        while True:
            try:
                return await cast(LLMPort, self._inner).invoke(request, schema)
            except LLMUnavailable as exc:
                await _async_sleep(_wait(exc, attempt))
                attempt += 1

    def invoke_tools(self, request: LLMToolRequest) -> LLMToolResponse:
        if not isinstance(self._inner, LLMToolPort):
            raise TypeError(f"{type(self._inner).__name__} does not implement LLMToolPort")
        attempt = 0
        while True:
            try:
                return self._inner.invoke_tools(request)
            except LLMUnavailable as exc:
                _sleep(_wait(exc, attempt))
                attempt += 1
