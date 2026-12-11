"""Model-boundary observer: counts dispatched calls and optionally records requests."""

from __future__ import annotations

from pydantic import BaseModel

from job_automation.shared.llm import LLMPort, LLMRequest, LLMResult


class CountingLLMPort(LLMPort):
    def __init__(self, inner: LLMPort, *, record_requests: bool = False) -> None:
        self._inner, self._record = inner, record_requests
        self.dispatched_calls = 0
        self.recorded_requests: list[LLMRequest] = []

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        self.dispatched_calls += 1
        if self._record:
            self.recorded_requests.append(request)
        return await self._inner.invoke(request, schema)
