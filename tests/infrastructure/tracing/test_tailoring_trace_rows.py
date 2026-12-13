"""S31-08: tailoring trace rows carry trace ids, prompt versions, Z timestamps and an object trace_meta."""

from __future__ import annotations

import asyncio
import re
from types import SimpleNamespace
from typing import Any, cast

from pydantic import BaseModel

from job_automation.infrastructure.tracing.trace_sink import (
    JsonlTraceSink,
    TracingLLMPort,
    read_recent_traces,
)
from job_automation.shared.ids import RequestId
from job_automation.shared.llm import LLMPriority, LLMRequest

_Z_STAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d+Z")


class _Draft(BaseModel):
    text: str = ""


class _SyntheticWriter:
    async def invoke(self, request: Any, schema: type[BaseModel]) -> Any:
        return SimpleNamespace(
            model_name="synthetic-writer",
            usage=SimpleNamespace(prompt_tokens=11, completion_tokens=7),
            value=_Draft(),
        )


def _request() -> LLMRequest:
    return LLMRequest(
        request_id=RequestId("req-synthetic-1"),
        prompt="synthetic prompt",
        cache_key="writer-v3",
        schema_name="_Draft",
        model_role="MODEL_WRITER",
        priority=LLMPriority.TAILORING,
        max_tokens=256,
        timeout_s=5.0,
        trace_meta={"fact_count": 4},
    )


def test_tailoring_trace_rows_schema(tmp_path: Any) -> None:
    sink = JsonlTraceSink(tmp_path)
    port = TracingLLMPort(
        cast(Any, _SyntheticWriter()), sink, workflow="tailoring", role="MODEL_WRITER", model="synthetic-writer"
    )
    asyncio.run(port.invoke(_request(), _Draft))

    rows = read_recent_traces(tmp_path)
    completed = [row for row in rows if row.get("event") == "call.completed"]
    assert len(completed) == 1
    row = completed[0]
    assert isinstance(row.get("trace_id"), str) and row["trace_id"]
    assert row.get("prompt_version") == "writer-v3"
    assert _Z_STAMP.fullmatch(str(row.get("ts"))), row.get("ts")
    assert row.get("trace_meta") == {"fact_count": 4}  # counts only; node and run_id are row fields


def test_writer_row_carries_graph_node_and_run_id(tmp_path: Any) -> None:
    """F1 (review-5): the real graph path sets the run context the writer row reads; ids only."""
    from dataclasses import replace

    from job_automation.jobs.application.pipeline import run_pipeline
    from tests.support.pipeline_fakes import _Fakes, posting

    sink = JsonlTraceSink(tmp_path)
    port = TracingLLMPort(
        cast(Any, _SyntheticWriter()), sink, workflow="tailoring", role="MODEL_WRITER", model="synthetic-writer"
    )
    fakes = _Fakes([posting("good")])

    async def tailor(job: Any) -> Any:
        await port.invoke(_request(), _Draft)
        return await fakes.tailor(job)

    ports = replace(fakes.ports(), tailor=tailor, seen=lambda keys: {})
    report = asyncio.run(run_pipeline(ports, max_requests=1, backoff=0.0))
    rows = [r for r in read_recent_traces(tmp_path) if r.get("event") == "call.completed"]
    assert len(rows) == 1
    assert rows[0].get("node") == "tailor" and rows[0].get("run_id") == report.run_id == "run-1"
    assert rows[0].get("prompt_version") == "writer-v3"


def test_cache_hit_row_carries_run_id_and_prompt_version(tmp_path: Any, monkeypatch: Any) -> None:
    from dataclasses import replace

    from job_automation.jobs.application.pipeline import run_pipeline
    from job_automation.orchestration import run_graph
    from tests.support.pipeline_fakes import _Fakes, posting

    monkeypatch.setattr(run_graph, "document_files", lambda *a, **k: {})
    sink = JsonlTraceSink(tmp_path)

    class _Service:
        async def gated(self, job: Any) -> Any:
            return SimpleNamespace(
                pair=None, resume_flags=(), letter_flags=(), outcome="passed", gate_calls=0, raw=None
            )

    tailor = run_graph.gated_tailor(
        cast(Any, _Service()),
        render_resume=lambda t: b"r",
        render_letter=lambda *a, **k: b"l",
        trace=sink.record_direct,
        prompt_version="writer-v3",
    )
    fakes = _Fakes([posting("good")])
    ports = replace(fakes.ports(), tailor=tailor, seen=lambda keys: {})
    report = asyncio.run(run_pipeline(ports, max_requests=1, backoff=0.0))
    rows = [r for r in read_recent_traces(tmp_path) if r.get("event") == "tailor.cache_hit"]
    assert len(rows) == 1
    assert rows[0].get("run_id") == report.run_id and rows[0].get("prompt_version") == "writer-v3"
    assert rows[0].get("node") == "tailor"
