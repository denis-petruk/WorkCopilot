"""Model-boundary observer: counts dispatched calls and optionally records requests."""

from __future__ import annotations

from typing import Any, cast

from pydantic import BaseModel

from job_automation.shared.llm import (
    LLMPort,
    LLMRequest,
    LLMResult,
    LLMToolPort,
    LLMToolRequest,
    LLMToolResponse,
)


class CountingLLMPort(LLMPort, LLMToolPort):
    def __init__(self, inner: LLMPort | LLMToolPort, *, record_requests: bool = False) -> None:
        self._inner, self._record = inner, record_requests
        self.dispatched_calls = 0
        self.recorded_requests: list[Any] = []
        self.recorded_tool_requests: list[LLMToolRequest] = []

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        self.dispatched_calls += 1
        if self._record:
            self.recorded_requests.append(request)
        return await cast(LLMPort, self._inner).invoke(request, schema)

    def invoke_tools(self, request: LLMToolRequest) -> LLMToolResponse:
        self.dispatched_calls += 1
        if self._record:
            self.recorded_requests.append(request)
            self.recorded_tool_requests.append(request)
        if not isinstance(self._inner, LLMToolPort):
            raise TypeError(f"{type(self._inner).__name__} does not implement LLMToolPort")
        return self._inner.invoke_tools(request)
