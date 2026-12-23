"""What a model trace row holds: ids, counts, timing and token use, never text from a request or an answer."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from pydantic import BaseModel

from job_automation.shared.ids import RequestId
from job_automation.shared.llm import (
    LLMMessage,
    LLMPriority,
    LLMRequest,
    LLMResult,
    UsageSnapshot,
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
            request_id=request.request_id, parsed=_Out(), model_name=_SECRET, raw_text=_SECRET,
            usage=UsageSnapshot(calls=1, prompt_tokens=50, completion_tokens=20),
        )


def _request(**fields: Any) -> LLMRequest:
    return LLMRequest(
        request_id=RequestId("req-1"), schema_name="_Out", model_role="MODEL_WRITER", priority=LLMPriority.TAILORING,
        max_tokens=100, timeout_s=1.0, cache_key="v1", messages=(LLMMessage(role="user", content=_SECRET),), **fields,
    )  # fmt: skip


def test_each_call_leaves_one_row_without_any_request_or_answer_text() -> None:
    rows: list[dict[str, object]] = []
    inner = _Port()
    port = TracingLLMPort(inner, rows.append, workflow="tailoring", role="MODEL_WRITER", model="configured-model")

    asyncio.run(port.invoke(_request(trace_meta={"turn": 2}, result_meta=lambda _: {"bullets_n": 4}), _Out))
    inner.error = RuntimeError(_SECRET)
    with pytest.raises(RuntimeError):
        asyncio.run(port.invoke(_request(), _Out))

    assert _SECRET not in json.dumps(rows)
    done, failed = rows
    assert (done["event"], done["request_id"], done["model"], done["prompt_version"]) == (
        "call.completed", "req-1", "configured-model", "v1",
    )  # fmt: skip
    assert (done["prompt_tokens"], done["completion_tokens"]) == (50, 20)
    assert done["trace_meta"] == {"turn": 2, "bullets_n": 4} and isinstance(done["elapsed_ms"], float)
    assert (failed["event"], failed["error"]) == ("call.failed", "RuntimeError")


def test_a_count_that_cannot_be_made_does_not_fail_the_call() -> None:
    def broken(_: object) -> dict[str, int]:
        raise KeyError("synthetic")

    rows: list[dict[str, object]] = []
    port = TracingLLMPort(_Port(), rows.append, workflow="tailoring", role="MODEL_WRITER", model="m")
    asyncio.run(port.invoke(_request(result_meta=broken), _Out))
    assert [row["event"] for row in rows] == ["call.completed"]


def test_the_step_and_run_reach_every_row_written_inside_it() -> None:
    with run_trace("match", "run-1"):
        assert run_trace_fields() == {"node": "match", "run_id": "run-1"}
    assert run_trace_fields() == {}
