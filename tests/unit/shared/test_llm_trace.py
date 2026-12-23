"""What a model trace row holds: ids, counts, timing and token use, never text from a request or an answer."""

from __future__ import annotations

import asyncio
import json

import pytest
from pydantic import BaseModel

from job_automation.shared.llm import (
    LLMMessage,
    LLMRequest,
    LLMResult,
)
from job_automation.shared.llm_trace import TracingLLMPort, run_trace, run_trace_fields

_SECRET = "SYNTHETIC-PRIVATE-TEXT"


class _Out(BaseModel):
    value: str = _SECRET


class _Port:
    error: Exception | None = None

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        if self.error:
            raise self.error
        return LLMResult(
            parsed=_Out(), model_name=_SECRET,
            prompt_tokens=50, completion_tokens=20,
        )


def _request() -> LLMRequest:
    return LLMRequest(
        model_role="MODEL_WRITER",
        max_tokens=100, timeout_s=1.0, prompt_version="v1",
        messages=(LLMMessage(role="user", content=_SECRET),),
    )  # fmt: skip


def test_each_call_leaves_one_row_without_any_request_or_answer_text() -> None:
    rows: list[dict[str, object]] = []
    inner = _Port()
    port = TracingLLMPort(inner, rows.append, workflow="tailoring", role="MODEL_WRITER", model="configured-model")

    asyncio.run(port.invoke(_request(), _Out))
    inner.error = RuntimeError(_SECRET)
    with pytest.raises(RuntimeError):
        asyncio.run(port.invoke(_request(), _Out))

    assert _SECRET not in json.dumps(rows)
    done, failed = rows
    assert (done["event"], done["model"], done["prompt_version"]) == (
        "call.completed", "configured-model", "v1",
    )  # fmt: skip
    assert (done["prompt_tokens"], done["completion_tokens"]) == (50, 20)
    assert isinstance(done["elapsed_ms"], float)
    assert (failed["event"], failed["error"]) == ("call.failed", "RuntimeError")


def test_the_step_and_run_reach_every_row_written_inside_it() -> None:
    with run_trace("match", "run-1"):
        assert run_trace_fields() == {"node": "match", "run_id": "run-1"}
    assert run_trace_fields() == {}
