"""ChatOllama structured-output adapter; configuration comes only from the injected settings."""

from __future__ import annotations

import asyncio
import json
import math
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any, Protocol

import httpx
import ollama
from langchain_ollama import ChatOllama
from pydantic import BaseModel, ValidationError

from job_automation.shared.llm import (
    LLMCancelled,
    LLMContextOverflow,
    LLMError,
    LLMPort,
    LLMRequest,
    LLMResult,
    LLMSchemaError,
    LLMTimeout,
    LLMUnsupportedCapability,
    ModelRole,
    UsageSnapshot,
)


class OllamaSettings(Protocol):
    """The settings the adapter reads; the entry point's ``AppSettings`` satisfies it."""

    @property
    def llm_num_ctx(self) -> int: ...
    @property
    def ollama_host(self) -> str: ...
    @property
    def ollama_keep_alive(self) -> str: ...
    @property
    def ollama_num_predict(self) -> int: ...
    @property
    def ollama_temperature(self) -> float: ...
    @property
    def ollama_reasoning(self) -> bool: ...
    @property
    def writer_temperature(self) -> float: ...


_MODEL_FIELDS: dict[str, str] = {
    "MODEL_EXTRACT": "model_extract",
    "MODEL_WRITER": "model_writer",
    "MODEL_FORM": "model_form",
}
_ROLE_MAP: dict[str, str] = {"system": "system", "user": "human", "assistant": "ai"}

RunnableFactory = Callable[[str, type[BaseModel], LLMRequest], Any]
_MAX_RUNNABLE_CACHE_SIZE = 32
_RunnableCacheKey = tuple[str, int, int, float, str, float, str, int | None, bool]


def _strip_local_authorization(request: httpx.Request) -> None:
    request.headers.pop("authorization", None)


async def _strip_local_authorization_async(request: httpx.Request) -> None:
    _strip_local_authorization(request)


class OllamaLLMAdapter(LLMPort):
    """One-role adapter using ChatOllama structured output with prefix caching.

    ``runnable_factory`` exists only for offline tests. Production code uses the
    default ChatOllama construction and never reads environment variables directly.
    """

    def __init__(
        self,
        settings: OllamaSettings,
        role: ModelRole,
        *,
        runnable_factory: RunnableFactory | None = None,
        local_only_transport: bool = False,
    ) -> None:
        self._settings = settings
        self._role = role
        self._runnable_factory = runnable_factory
        self._local_only_transport = local_only_transport
        self._runnable_cache: OrderedDict[_RunnableCacheKey, Any] = OrderedDict()

    def model_name(self) -> str:
        raw_name = getattr(self._settings, _MODEL_FIELDS[self._role])
        if not isinstance(raw_name, str):
            raise LLMUnsupportedCapability(f"{self._role} is not configured")
        name = raw_name.strip()
        if not name:
            raise LLMUnsupportedCapability(f"{self._role} is not configured")
        return name

    def temperature(self) -> float:
        return (
            self._settings.writer_temperature
            if self._role == "MODEL_WRITER"
            else self._settings.ollama_temperature
        )

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        if request.model_role != self._role:
            raise LLMUnsupportedCapability(
                f"adapter role {self._role} cannot serve {request.model_role}"
            )
        name = self.model_name()
        runnable = (
            self._runnable_factory(name, schema, request)
            if self._runnable_factory is not None
            else self._build_runnable(name, schema, request)
        )
        payload: Any = (
            [(_ROLE_MAP[msg.role], msg.content) for msg in request.resolved_messages()]
            if request.messages
            else request.prompt
        )
        started = time.perf_counter()
        try:
            raw = await runnable.ainvoke(payload)
        except (asyncio.CancelledError, LLMCancelled, LLMError):
            raise
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise LLMTimeout("local Ollama request timed out") from exc
        except ollama.ResponseError as exc:
            raise _classify_ollama_response_error(exc, self._role) from exc
        except (ollama.RequestError, httpx.HTTPError, ConnectionError, OSError) as exc:
            raise LLMError("local Ollama endpoint could not be reached") from exc

        elapsed_ms = max(0.0, (time.perf_counter() - started) * 1000.0)
        parsed, raw_message = _parse_structured(raw, schema)
        return LLMResult(
            request_id=request.request_id,
            parsed=parsed,
            model_name=name,
            usage=_extract_usage(raw_message, elapsed_ms),
            raw_text=_extract_raw_text(raw_message, raw),
        )

    def _build_runnable(self, name: str, schema: type[BaseModel], request: LLMRequest) -> Any:
        num_ctx = min(self._settings.llm_num_ctx, request.context_limit)
        num_predict = min(request.max_tokens, self._settings.ollama_num_predict)
        temperature = self.temperature() if request.temperature is None else request.temperature
        keep_alive = self._settings.ollama_keep_alive
        reasoning = self._settings.ollama_reasoning
        cache_key: _RunnableCacheKey = (
            name,
            num_ctx,
            num_predict,
            temperature,
            keep_alive,
            request.timeout_s,
            schema.__name__,
            request.seed,
            reasoning,
        )
        cached = self._runnable_cache.get(cache_key)
        if cached is not None:
            self._runnable_cache.move_to_end(cache_key)
            return cached
        llm_kwargs: dict[str, Any] = {
            "model": name,
            "base_url": self._settings.ollama_host,
            "temperature": temperature,
            "num_ctx": num_ctx,
            "num_predict": num_predict,
            "keep_alive": keep_alive,
            "reasoning": reasoning,
            "client_kwargs": {"timeout": request.timeout_s},
        }
        if self._local_only_transport:
            llm_kwargs["client_kwargs"] = {
                "timeout": request.timeout_s,
                "follow_redirects": False,
                "trust_env": False,
                "headers": {"Authorization": "benchmark-local"},
            }
            llm_kwargs["sync_client_kwargs"] = {"event_hooks": {"request": [_strip_local_authorization]}}
            llm_kwargs["async_client_kwargs"] = {"event_hooks": {"request": [_strip_local_authorization_async]}}
        if request.seed is not None:
            llm_kwargs["seed"] = request.seed
        runnable = ChatOllama(**llm_kwargs).with_structured_output(
            schema.model_json_schema(),
            method="json_schema",
            include_raw=True,
        )
        if len(self._runnable_cache) >= _MAX_RUNNABLE_CACHE_SIZE:
            self._runnable_cache.popitem(last=False)
        self._runnable_cache[cache_key] = runnable
        return runnable


_DETAIL_MAX_CHARS = 160


def _ollama_detail(exc: ollama.ResponseError) -> str:
    """One line, control characters stripped, at most 160 characters; empty when none."""
    raw = str(exc)
    cleaned = "".join(" " if ch in "\r\n\t" else ch for ch in raw if ch in "\r\n\t" or ch.isprintable())
    collapsed = " ".join(cleaned.split())
    return collapsed[:_DETAIL_MAX_CHARS].rstrip()


def _classify_ollama_response_error(exc: ollama.ResponseError, role: ModelRole) -> LLMError:
    message = str(exc).casefold()
    if exc.status_code == 404 or "not found" in message:
        return LLMUnsupportedCapability(f"{role} model is unavailable in Ollama")
    if "context" in message and any(
        token in message for token in ("length", "overflow", "exceed", "too long")
    ):
        return LLMContextOverflow("local Ollama request exceeded context window")
    detail = _ollama_detail(exc)
    if not detail:
        return LLMError(f"local Ollama returned error status {exc.status_code}")
    return LLMError(f"local Ollama returned error status {exc.status_code}: {detail}")


def _parse_structured(result: Any, schema: type[BaseModel]) -> tuple[BaseModel, Any]:
    if isinstance(result, dict) and "parsed" in result:
        payload, raw_message = result.get("parsed"), result.get("raw")
    else:
        payload, raw_message = result, result
    error = LLMSchemaError(f"structured output failed {schema.__name__} validation")
    error.raw_text = _extract_raw_text(raw_message, result)  # kept so a skipped posting can be explained
    if payload is None:
        error.args = (f"structured output failed {schema.__name__} parsing",)
        raise error
    try:
        return schema.model_validate(json.loads(payload) if isinstance(payload, str) else payload), raw_message
    except (ValidationError, TypeError, ValueError) as exc:
        raise error from exc


def _extract_raw_text(raw_message: Any, result: Any) -> str | None:
    content = getattr(raw_message, "content", None)
    if isinstance(content, str):
        return content
    return result if isinstance(result, str) else None


def _first_numeric(*values: object) -> int | float | None:
    for value in values:
        if not isinstance(value, bool) and isinstance(value, int | float) and math.isfinite(float(value)):
            return value
    return None


def _nonneg_int(value: int | float | None) -> int:
    return max(0, int(value)) if value is not None else 0


def _ns_to_ms(ns: int | float) -> float:
    return max(0.0, round(float(ns) / 1_000_000.0, 2))


def _extract_usage(raw: Any, elapsed_ms: float) -> UsageSnapshot:
    meta = getattr(raw, "response_metadata", None)
    usage = getattr(raw, "usage_metadata", None)
    metadata = meta if isinstance(meta, dict) else {}
    usage_metadata = usage if isinstance(usage, dict) else {}

    prompt_tokens = _nonneg_int(_first_numeric(metadata.get("prompt_eval_count"), usage_metadata.get("input_tokens")))
    completion_tokens = _nonneg_int(_first_numeric(metadata.get("eval_count"), usage_metadata.get("output_tokens")))

    input_details = usage_metadata.get("input_token_details")
    cached_val = _first_numeric(
        metadata.get("prompt_eval_cached_count"),
        input_details.get("cache_read") if isinstance(input_details, dict) else None,
    )
    cached_available = cached_val is not None
    cached_tokens = _nonneg_int(cached_val)

    raw_eval_ns = _first_numeric(metadata.get("prompt_eval_duration"))
    raw_total_ns = _first_numeric(metadata.get("total_duration"))

    return UsageSnapshot(
        calls=1,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cached_prompt_tokens=cached_tokens,
        prompt_eval_duration_ms=_ns_to_ms(raw_eval_ns) if raw_eval_ns is not None else 0.0,
        cached_tokens_available=cached_available,
        fresh_prompt_tokens=max(0, prompt_tokens - cached_tokens) if cached_available else None,
        reported_cache_hit_ratio=(
            round(min(1.0, max(0.0, cached_tokens / prompt_tokens)), 4)
            if cached_available and prompt_tokens > 0
            else None
        ),
        prompt_eval_duration_available=raw_eval_ns is not None,
        inference_duration_ms=_ns_to_ms(raw_total_ns) if raw_total_ns is not None else round(elapsed_ms, 2),
    )
