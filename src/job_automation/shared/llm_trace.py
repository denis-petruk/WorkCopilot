"""One line per model call: ids, counts, timing and token use, never text from the person or the posting."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar

from pydantic import BaseModel

from job_automation.shared.llm import (
    LLMPort,
    LLMRequest,
    LLMResult,
    LLMSchemaError,
    ModelRole,
)

Sink = Callable[[dict[str, object]], None]
"""Writes one trace row; it must never raise, so a trace cannot fail a call."""

_RUN: ContextVar[dict[str, object] | None] = ContextVar("run_trace", default=None)


@contextmanager
def run_trace(node: str, run_id: str) -> Iterator[None]:
    """Attribute the model calls made inside the block to a graph node of a run."""
    token = _RUN.set({"node": node, "run_id": run_id})
    try:
        yield
    finally:
        _RUN.reset(token)


def run_trace_fields() -> dict[str, object]:
    """The ``node`` and ``run_id`` of the active run context."""
    return dict(_RUN.get() or {})


class TracingLLMPort(LLMPort):
    """Wrap a model port so that each call leaves one row. Requests carry only code-chosen names and counts."""

    def __init__(
        self, inner: LLMPort, sink: Sink, *, workflow: str, role: ModelRole, model: str
    ) -> None:
        self._inner, self._sink = inner, sink
        self._base: dict[str, object] = {"workflow": workflow, "role": role, "model": model or role}

    @contextmanager
    def _row(self, fields: dict[str, object]) -> Iterator[dict[str, object]]:
        row = {**self._base, **fields}
        started = time.perf_counter()
        try:
            yield row
            row["event"] = "call.completed"
        except BaseException as exc:
            row.update(event="call.failed", error=type(exc).__name__)
            if isinstance(exc, LLMSchemaError):
                if exc.reason is not None:
                    row["schema_reason"] = exc.reason.value
                if exc.completion_tokens is not None:
                    row["completion_tokens"] = exc.completion_tokens
            raise
        finally:
            row["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 1)
            self._sink(row)

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        fields: dict[str, object] = {
            "request_id": request.request_id, "schema": request.schema_name, "prompt_version": request.cache_key,
        }  # fmt: skip
        with self._row(fields) as row:
            result = await self._inner.invoke(request, schema)
            row.update(prompt_tokens=result.usage.prompt_tokens, completion_tokens=result.usage.completion_tokens)
            meta: dict[str, object] = dict(request.trace_meta)
            with suppress(Exception):  # a count that cannot be made never fails the call
                if request.result_meta:
                    meta.update(request.result_meta(result))
            if meta:
                row["trace_meta"] = {k: v for k, v in meta.items() if type(v) is int}
        return result


class TracePublisher:
    """Where the parsers' calls are traced."""

    def __init__(self, sink: Sink) -> None:
        self.sink = sink

    def wrap(self, llm: LLMPort, *, workflow: str, role: ModelRole, model: str) -> LLMPort:
        return TracingLLMPort(llm, self.sink, workflow=workflow, role=role, model=model)
