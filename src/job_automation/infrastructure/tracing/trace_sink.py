"""JSONL trace sink and LLM tracing wrapper under ``<app_data_root>/traces/``."""

from __future__ import annotations

import json
import os
import stat
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from job_automation.infrastructure.storage.sqlite import private_directory, require_private_file
from job_automation.shared.errors import PersistenceError
from job_automation.shared.llm import (
    LLMPort,
    LLMRequest,
    LLMResult,
    LLMSchemaError,
    LLMToolPort,
    LLMToolRequest,
    LLMToolResponse,
    ModelRole,
    SchemaFailure,
)
from job_automation.shared.llm_trace import TraceEvent, TracePublisher, run_trace_fields


def append_private(
    directory: Path,
    name: str,
    data: bytes,
    lock: threading.Lock,
    *,
    required: bool = False,
    tighten: bool = False,
    header: bytes = b"",
) -> None:
    """Append to a private regular file without following symlinks; failures propagate only when ``required``.

    ``tighten`` accepts a user-owned single-link file with wider permissions (a checked-out tracked file) and
    narrows it to 0600 before writing. ``header`` is written first, through the same descriptor, when the file is empty.
    """
    try:
        private_directory(directory)
        with lock:
            flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK
            fd = os.open(directory / name, flags, 0o600)
            try:
                info = os.fstat(fd)
                if tighten:
                    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
                        raise PersistenceError("storage:unsafe_private_file")
                    os.fchmod(fd, 0o600)
                else:
                    require_private_file(info)
                payload = (header if info.st_size == 0 else b"") + data
                if os.write(fd, payload) != len(payload):
                    raise OSError("incomplete private record")
            finally:
                os.close(fd)
    except (OSError, PersistenceError):
        if required:
            raise


def _append_jsonl(traces_dir: Path, lock: threading.Lock, record: dict[str, Any], *, required: bool = False) -> None:
    """Append to a private regular file; propagate write failure only for required evidence."""
    day = datetime.now(UTC).strftime("%Y-%m-%d")
    line = (json.dumps(record, ensure_ascii=False, default=str) + "\n").encode("utf-8")
    append_private(traces_dir, f"{day}.jsonl", line, lock, required=required)


def _compact_event(event: TraceEvent) -> dict[str, Any]:
    """Flatten a typed TraceEvent into a concise, human-inspectable JSONL record."""
    data = event.model_dump(mode="json", exclude_none=True)
    ctx = data.get("context", {})
    record: dict[str, Any] = {
        "ts": data.get("occurred_at_utc"),
        "event": data.get("event_type"),
        "workflow": ctx.get("workflow_name"),
        "node": ctx.get("node_name"),
        "trace_id": ctx.get("trace_id"),
    }
    if (run_id := run_trace_fields().get("run_id")) is not None:  # published inside the node's context
        record["run_id"] = run_id
    if "identity" in data:
        ident = data["identity"]
        record["role"] = ident.get("model_role")
        record["model"] = ident.get("returned_model") or ident.get("requested_model")
        record["prompt_id"] = ident.get("prompt_id")
        if ident.get("prompt_version"):
            record["prompt_version"] = ident["prompt_version"]
        record["schema_id"] = ident.get("schema_id")
    if "metrics" in data:
        metrics = data["metrics"]
        if metrics.get("prompt_eval_count") is not None:
            record["prompt_tokens"] = metrics["prompt_eval_count"]
        if metrics.get("eval_count") is not None:
            record["completion_tokens"] = metrics["eval_count"]
        elapsed = metrics.get("client_elapsed_ns") or metrics.get("total_duration_ns")
        if elapsed is not None:
            record["elapsed_ms"] = round(elapsed / 1_000_000, 1)
    if "outcome" in data:
        record["outcome"] = data["outcome"]
    if "error" in data:
        record["error"] = data["error"].get("code")
    if "status" in data:
        record["status"] = data["status"]
    return record


class JsonlTraceSink:
    """Thread-safe, user-only (0600) JSONL sink for ``TracePublisher``."""

    def __init__(self, app_data_root: Path) -> None:
        self._dir = app_data_root / "traces"
        self._lock = threading.Lock()

    @property
    def traces_dir(self) -> Path:
        return self._dir

    def __call__(self, event: TraceEvent, /) -> None:
        _append_jsonl(self._dir, self._lock, _compact_event(event))

    def record_direct(self, record: dict[str, Any], *, required: bool = False) -> None:
        _append_jsonl(self._dir, self._lock, record, required=required)


class TracingLLMPort(LLMPort, LLMToolPort):
    """Wrap any ``LLMPort`` / ``LLMToolPort`` so writer, form, and recommendation calls are recorded to JSONL traces."""

    def __init__(
        self,
        inner: LLMPort | LLMToolPort,
        sink: JsonlTraceSink,
        *,
        workflow: str,
        role: ModelRole,
        model: str,
    ) -> None:
        self._inner = inner
        self._sink = sink
        self._workflow = workflow
        self._role = role
        self._model = model

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        started = time.perf_counter()
        base: dict[str, Any] = {
            "ts": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "trace_id": uuid.uuid4().hex,
            "workflow": self._workflow,
            "node": schema.__name__,
            "role": self._role,
            "model": self._model or self._role,
            "schema_id": schema.__name__,
            **run_trace_fields(),
        }
        if request.cache_key:
            base["prompt_version"] = request.cache_key
        try:
            result = await self._inner.invoke(request, schema)  # type: ignore[union-attr]
        except BaseException as exc:
            elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
            self._sink.record_direct({
                **base,
                "event": "call.failed",
                "elapsed_ms": elapsed_ms,
                "error": type(exc).__name__,
                **({"completion_tokens": exc.completion_tokens} if isinstance(exc, LLMSchemaError)
                   and type(exc.completion_tokens) is int and 0 <= exc.completion_tokens <= request.max_tokens else {}),
                **({"schema_reason": exc.reason.value}
                   if isinstance(exc, LLMSchemaError) and isinstance(exc.reason, SchemaFailure) else {}),
            })
            raise
        elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
        extra: dict[str, int] = {}
        if request.result_meta is not None:
            try:
                extra = {k: v for k, v in request.result_meta(result).items() if type(v) is int}
            except Exception:
                extra = {}
        merged = {**request.trace_meta, **extra}
        self._sink.record_direct({
            **base,
            "event": "call.completed",
            "model": result.model_name or base["model"],
            "prompt_tokens": result.usage.prompt_tokens,
            "completion_tokens": result.usage.completion_tokens,
            "elapsed_ms": elapsed_ms,
            **({"trace_meta": merged} if merged else {}),
        })
        return result

    def invoke_tools(self, request: LLMToolRequest) -> LLMToolResponse:
        if not isinstance(self._inner, LLMToolPort):
            raise TypeError(f"{type(self._inner).__name__} does not implement LLMToolPort")
        started = time.perf_counter()
        base: dict[str, Any] = {
            "ts": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "trace_id": uuid.uuid4().hex,
            "workflow": self._workflow,
            "node": request.prompt_id,
            "role": self._role,
            "model": self._model or self._role,
            "prompt_id": request.prompt_id,
            "prompt_version": request.prompt_version,
            **run_trace_fields(),
        }
        try:
            response = self._inner.invoke_tools(request)
        except BaseException as exc:
            elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
            self._sink.record_direct({
                **base,
                "event": "call.failed",
                "elapsed_ms": elapsed_ms,
                "error": type(exc).__name__,
            })
            raise
        elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
        safe_meta = {
            k: v
            for k, v in request.trace_meta.items()
            if type(v) is int or (isinstance(v, str) and len(v) <= 32 and v.replace("_", "").isalnum())
        }
        self._sink.record_direct({
            **base,
            "event": "call.completed",
            "prompt_tokens": response.input_tokens,
            "completion_tokens": response.output_tokens,
            "tool_calls_n": len(response.tool_calls),
            "elapsed_ms": elapsed_ms,
            **({"trace_meta": safe_meta} if safe_meta else {}),
        })
        return response


def build_trace_sink(app_data_root: Path) -> JsonlTraceSink:
    return JsonlTraceSink(app_data_root)


def build_trace_publisher(app_data_root: Path) -> TracePublisher:
    return TracePublisher(JsonlTraceSink(app_data_root))


def read_recent_traces(app_data_root: Path, *, limit: int = 30) -> list[dict[str, Any]]:
    """Return up to ``limit`` most recent trace records (newest first)."""
    traces_dir = app_data_root / "traces"
    if not traces_dir.is_dir():
        return []
    files = sorted(traces_dir.glob("*.jsonl"), reverse=True)
    collected: list[dict[str, Any]] = []
    for path in files:
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for raw in reversed(lines):
            if not raw.strip():
                continue
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                collected.append(parsed)
                if len(collected) >= limit:
                    return collected
    return collected
