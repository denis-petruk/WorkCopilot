"""The pace of requests, and one retry after a wait when the provider is busy or unreachable."""

from __future__ import annotations

import asyncio
import threading
import time

from pydantic import BaseModel

from job_automation.shared.llm import LLMPort, LLMRequest, LLMResult, LLMUnavailable

WAIT_S = 15.0  # when the provider names no wait
MAX_WAIT_S = 120.0  # a longer asked-for wait is not slept through here: the run pauses instead
GAP_S = 1.6  # between the starts of two requests: NVIDIA allows about 40 a minute

_sleep = asyncio.sleep  # a module name so tests use a fake clock


class _Pace:
    """When the next request may start, for every port of this program and all its threads."""

    def __init__(self) -> None:
        self._lock, self._next = threading.Lock(), 0.0

    async def turn(self) -> None:
        with self._lock:
            now = time.monotonic()
            start = max(now, self._next)
            self._next = start + GAP_S
        if start > now:
            await _wait_turn(start - now)

    def hold(self, seconds: float) -> None:
        """The provider is busy: nobody else starts before the wait is over either."""
        with self._lock:
            self._next = max(self._next, time.monotonic() + seconds)


_wait_turn = asyncio.sleep
_PACE = _Pace()


class RetryingLLMPort(LLMPort):
    def __init__(self, inner: LLMPort) -> None:
        self._inner = inner

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        await _PACE.turn()
        try:
            return await self._inner.invoke(request, schema)
        except LLMUnavailable as exc:
            wait = WAIT_S if exc.retry_after is None else exc.retry_after
            if wait > MAX_WAIT_S:
                raise
        _PACE.hold(wait)
        await _sleep(wait)
        await _PACE.turn()
        return await self._inner.invoke(request, schema)
