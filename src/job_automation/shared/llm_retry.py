"""One retry, after a wait, when the provider is busy or unreachable.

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

WAIT_S = 15.0  # when the provider names no wait
MAX_WAIT_S = 120.0  # a longer asked-for wait is not slept through here: the run pauses instead

_async_sleep = asyncio.sleep  # module names so tests use a fake clock
_sleep = time.sleep
_give_ups = 0


def give_ups() -> int:
    """How often the retry ran out in this process: a caller that swallows the error can still see the outage."""
    return _give_ups


def _give_up(exc: LLMUnavailable) -> LLMUnavailable:
    global _give_ups
    _give_ups += 1
    return exc


def _wait(exc: LLMUnavailable) -> float:
    wait = WAIT_S if exc.retry_after is None else exc.retry_after
    if wait > MAX_WAIT_S:
        raise _give_up(exc)
    return wait


class RetryingLLMPort(LLMPort, LLMToolPort):
    def __init__(self, inner: LLMPort | LLMToolPort) -> None:
        self._inner = inner

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        inner = cast(LLMPort, self._inner)
        try:
            return await inner.invoke(request, schema)
        except LLMUnavailable as exc:
            await _async_sleep(_wait(exc))
        try:
            return await inner.invoke(request, schema)
        except LLMUnavailable as exc:
            raise _give_up(exc) from None

    def invoke_tools(self, request: LLMToolRequest) -> LLMToolResponse:
        if not isinstance(self._inner, LLMToolPort):
            raise TypeError(f"{type(self._inner).__name__} does not implement LLMToolPort")
        try:
            return self._inner.invoke_tools(request)
        except LLMUnavailable as exc:
            _sleep(_wait(exc))
        try:
            return self._inner.invoke_tools(request)
        except LLMUnavailable as exc:
            raise _give_up(exc) from None
