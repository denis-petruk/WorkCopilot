"""One retry, after a wait, when the provider is busy or unreachable."""

from __future__ import annotations

import asyncio

from pydantic import BaseModel

from job_automation.shared.llm import LLMPort, LLMRequest, LLMResult, LLMUnavailable

WAIT_S = 15.0  # when the provider names no wait
MAX_WAIT_S = 120.0  # a longer asked-for wait is not slept through here: the run pauses instead

_sleep = asyncio.sleep  # a module name so tests use a fake clock


class RetryingLLMPort(LLMPort):
    def __init__(self, inner: LLMPort) -> None:
        self._inner = inner

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        try:
            return await self._inner.invoke(request, schema)
        except LLMUnavailable as exc:
            wait = WAIT_S if exc.retry_after is None else exc.retry_after
            if wait > MAX_WAIT_S:
                raise
        await _sleep(wait)
        return await self._inner.invoke(request, schema)
