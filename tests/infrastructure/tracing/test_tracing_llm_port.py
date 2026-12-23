"""Tracing LLM port records calls."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from pydantic import BaseModel

from job_automation.infrastructure.tracing.trace_sink import (
    TracingLLMPort,
    build_trace_publisher,
    build_trace_sink,
)
from job_automation.shared.ids import RequestId
from job_automation.shared.llm import LLMMessage, LLMPriority, LLMRequest, LLMResult, UsageSnapshot
from tests.support.traces import read_recent_traces


def test_tracing_llm_port_records_completed_and_failed_calls(tmp_path: Path) -> None:
    root = tmp_path / "data"
    sink = build_trace_sink(root)

    class _DummySchema(BaseModel):
        ok: bool = True

    class _Port:
        def __init__(self, error: Exception | None = None) -> None:
            self.error = error

        async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
            if self.error:
                raise self.error
            return LLMResult(
                request_id=request.request_id, parsed=_DummySchema(), model_name="writer-model",
                usage=UsageSnapshot(calls=1, prompt_tokens=50, completion_tokens=20),
            )

    req = LLMRequest(
        request_id=RequestId("req-1"),
        schema_name="_DummySchema",
        model_role="MODEL_WRITER",
        priority=LLMPriority.TAILORING,
        max_tokens=100,
        timeout_s=10.0,
        messages=(LLMMessage(role="user", content="hi"),),
    )
    ok_port = TracingLLMPort(_Port(), sink, workflow="tailoring", role="MODEL_WRITER", model="writer-model")
    asyncio.run(ok_port.invoke(req, _DummySchema))

    failing = _Port(RuntimeError("boom"))
    fail_port = TracingLLMPort(failing, sink, workflow="forms", role="MODEL_FORM", model="form-model")
    with pytest.raises(RuntimeError, match="boom"):
        asyncio.run(fail_port.invoke(req, _DummySchema))

    rows = read_recent_traces(root, limit=5)
    assert len(rows) == 2
    assert rows[0]["event"] == "call.failed" and rows[0]["error"] == "RuntimeError"
    assert rows[1]["event"] == "call.completed" and rows[1]["prompt_tokens"] == 50

    publisher = build_trace_publisher(root)
    with publisher.scope("job_search", "extract_job_requirements"):
        pass
    assert len(read_recent_traces(root, limit=10)) >= 4
