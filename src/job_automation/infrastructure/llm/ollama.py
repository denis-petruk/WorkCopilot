"""ChatOllama structured-output adapter; configuration comes only from the injected settings."""

from __future__ import annotations

import asyncio
import json
import math
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from typing import Any, Protocol

import httpx
import ollama
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_ollama import ChatOllama
from pydantic import BaseModel, ValidationError

from job_automation.shared.llm import (
    LLMCancelled,
    LLMChatMessage,
    LLMContextOverflow,
    LLMError,
    LLMPort,
    LLMRequest,
    LLMResult,
    LLMSchemaError,
    LLMTimeout,
    LLMToolPort,
    LLMToolRequest,
    LLMToolResponse,
    LLMUnsupportedCapability,
    ModelRole,
    ToolCallItem,
    UsageSnapshot,
)

_MAX_VALIDATION_ITEMS = 5


class OllamaCallError(LLMError):
    """Endpoint failure; ``partial_usage`` carries prompt/eval counts only when Ollama reported them."""

    def __init__(self, message: str, *, partial_usage: Mapping[str, int] | None = None) -> None:
        super().__init__(message)
        self.partial_usage = partial_usage


class OllamaSchemaError(LLMSchemaError):
    """Structured output failed validation; carries field names and error types, never values."""

    def __init__(
        self,
        message: str,
        *,
        validation_loc: tuple[str, ...] = (),
        validation_type: tuple[str, ...] = (),
        partial_usage: Mapping[str, int] | None = None,
    ) -> None:
        super().__init__(message)
        self.validation_loc = validation_loc
        self.validation_type = validation_type
        self.partial_usage = partial_usage


def _schema_field_names(schema: type[BaseModel]) -> frozenset[str]:
    """Every property name in the schema's JSON form, including nested models."""
    names: set[str] = set()

    def walk(node: object) -> None:
        if isinstance(node, dict):
            properties = node.get("properties")
            if isinstance(properties, dict):
                names.update(key for key in properties if isinstance(key, str))
            for child in node.values():
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(schema.model_json_schema())
    return frozenset(names)


def _validation_details(exc: Exception, schema: type[BaseModel]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Schema field names and integer indices from ``exc.errors()`` plus error types; msg, input and ctx dropped."""
    errors = getattr(exc, "errors", None)
    if not callable(errors):
        return (), ()
    names = _schema_field_names(schema)
    locs: list[str] = []
    types: list[str] = []
    for error in errors():
        if not isinstance(error, Mapping):
            continue
        for part in error.get("loc", ()):
            if isinstance(part, bool):
                continue
            if isinstance(part, int) or (isinstance(part, str) and part in names):
                locs.append(str(part))
        error_type = error.get("type")
        if isinstance(error_type, str):
            types.append(error_type)
    return tuple(locs[:_MAX_VALIDATION_ITEMS]), tuple(types[:_MAX_VALIDATION_ITEMS])


def _partial_usage(raw: Any) -> Mapping[str, int] | None:
    """Prompt and eval counts the response reported, or None when neither was reported."""
    meta = getattr(raw, "response_metadata", None)
    if not isinstance(meta, dict):
        return None
    counts = {
        key: meta[key]
        for key in ("prompt_eval_count", "eval_count")
        if isinstance(meta.get(key), int) and not isinstance(meta.get(key), bool)
    }
    return counts or None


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
ToolRunnableFactory = Callable[[str, LLMToolRequest], Any]
_MAX_RUNNABLE_CACHE_SIZE = 32
_RunnableCacheKey = tuple[str, int, int, float, str, float, type[BaseModel], int | None, bool]
_ToolCacheKey = tuple[str, int, int, float, str, float, bool, str]


def _strip_local_authorization(request: httpx.Request) -> None:
    request.headers.pop("authorization", None)


async def _strip_local_authorization_async(request: httpx.Request) -> None:
    _strip_local_authorization(request)


class OllamaLLMAdapter(LLMPort, LLMToolPort):
    """One-role adapter using ChatOllama structured output and tool calling with prefix caching.

    ``runnable_factory`` and ``tool_runnable_factory`` exist only for offline tests. Production code uses
    the default ChatOllama construction and never reads environment variables directly.
    """

    def __init__(
        self,
        settings: OllamaSettings,
        role: ModelRole,
        *,
        runnable_factory: RunnableFactory | None = None,
        tool_runnable_factory: ToolRunnableFactory | None = None,
        local_only_transport: bool = False,
    ) -> None:
        self._settings = settings
        self._role = role
        self._runnable_factory = runnable_factory
        self._tool_runnable_factory = tool_runnable_factory
        self._local_only_transport = local_only_transport
        self._runnable_cache: OrderedDict[_RunnableCacheKey, Any] = OrderedDict()
        self._tool_cache: OrderedDict[_ToolCacheKey, Any] = OrderedDict()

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
        mapped: LLMError | None = None
        try:
            raw = await runnable.ainvoke(payload)
        except (asyncio.CancelledError, LLMCancelled, LLMError):
            raise
        except (TimeoutError, httpx.TimeoutException):
            mapped = LLMTimeout("local Ollama request timed out")
        except ollama.ResponseError as exc:
            mapped = _classify_ollama_response_error(exc, self._role)
        except (ollama.RequestError, httpx.HTTPError, ConnectionError, OSError):
            mapped = OllamaCallError("local Ollama endpoint could not be reached")
        if mapped is not None:  # raised outside the handler so no vendor exception is chained (G5)
            raise mapped

        elapsed_ms = max(0.0, (time.perf_counter() - started) * 1000.0)
        parsed, raw_message = _parse_structured(raw, schema)
        return LLMResult(
            request_id=request.request_id,
            parsed=parsed,
            model_name=name,
            usage=_extract_usage(raw_message, elapsed_ms),
            raw_text=_extract_raw_text(raw_message, raw),
        )

    def invoke_tools(self, request: LLMToolRequest) -> LLMToolResponse:
        if request.model_role != self._role:
            raise LLMUnsupportedCapability(
                f"adapter role {self._role} cannot serve {request.model_role}"
            )
        name = self.model_name()
        runnable = (
            self._tool_runnable_factory(name, request)
            if self._tool_runnable_factory is not None
            else self._build_tool_runnable(name, request)
        )
        payload = [_to_langchain_message(msg) for msg in request.messages]
        started = time.perf_counter()
        mapped: LLMError | None = None
        try:
            raw = runnable.invoke(payload)
        except (LLMCancelled, LLMError):
            raise
        except (TimeoutError, httpx.TimeoutException):
            mapped = LLMTimeout("local Ollama request timed out")
        except ollama.ResponseError as exc:
            mapped = _classify_ollama_response_error(exc, self._role)
        except (ollama.RequestError, httpx.HTTPError, ConnectionError, OSError):
            mapped = OllamaCallError("local Ollama endpoint could not be reached")
        if mapped is not None:  # raised outside the handler so no vendor exception is chained (G5)
            raise mapped
        elapsed_ms = max(0.0, (time.perf_counter() - started) * 1000.0)
        return _parse_tool_response(raw, elapsed_ms)

    def _chat_ollama_kwargs(
        self,
        name: str,
        *,
        num_ctx: int,
        num_predict: int,
        temperature: float,
        keep_alive: str,
        timeout_s: float,
        reasoning: bool,
        seed: int | None = None,
    ) -> dict[str, Any]:
        llm_kwargs: dict[str, Any] = {
            "model": name,
            "base_url": self._settings.ollama_host,
            "temperature": temperature,
            "num_ctx": num_ctx,
            "num_predict": num_predict,
            "keep_alive": keep_alive,
            "reasoning": reasoning,
            "client_kwargs": {"timeout": timeout_s},
        }
        if self._local_only_transport:
            llm_kwargs["client_kwargs"] = {
                "timeout": timeout_s,
                "follow_redirects": False,
                "trust_env": False,
                "headers": {"Authorization": "benchmark-local"},
            }
            llm_kwargs["sync_client_kwargs"] = {"event_hooks": {"request": [_strip_local_authorization]}}
            llm_kwargs["async_client_kwargs"] = {"event_hooks": {"request": [_strip_local_authorization_async]}}
        if seed is not None:
            llm_kwargs["seed"] = seed
        return llm_kwargs

    def _build_tool_runnable(self, name: str, request: LLMToolRequest) -> Any:
        num_ctx = self._settings.llm_num_ctx
        num_predict = (
            min(request.max_tokens, self._settings.ollama_num_predict)
            if request.max_tokens is not None
            else self._settings.ollama_num_predict
        )
        temperature = self.temperature() if request.temperature is None else request.temperature
        keep_alive = self._settings.ollama_keep_alive
        reasoning = self._settings.ollama_reasoning
        timeout_s = float(getattr(self._settings, "llm_timeout_s", 180.0))
        tool_defs = [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": dict(tool.parameters_schema),
                },
            }
            for tool in request.tools
        ]
        tools_sig = json.dumps(tool_defs, sort_keys=True)
        cache_key: _ToolCacheKey = (
            name, num_ctx, num_predict, temperature, keep_alive, timeout_s, reasoning, tools_sig
        )
        cached = self._tool_cache.get(cache_key)
        if cached is not None:
            self._tool_cache.move_to_end(cache_key)
            return cached
        llm_kwargs = self._chat_ollama_kwargs(
            name,
            num_ctx=num_ctx,
            num_predict=num_predict,
            temperature=temperature,
            keep_alive=keep_alive,
            timeout_s=timeout_s,
            reasoning=reasoning,
        )
        runnable = ChatOllama(**llm_kwargs).bind_tools(tool_defs)
        if len(self._tool_cache) >= _MAX_RUNNABLE_CACHE_SIZE:
            self._tool_cache.popitem(last=False)
        self._tool_cache[cache_key] = runnable
        return runnable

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
            schema,
            request.seed,
            reasoning,
        )
        cached = self._runnable_cache.get(cache_key)
        if cached is not None:
            self._runnable_cache.move_to_end(cache_key)
            return cached
        llm_kwargs = self._chat_ollama_kwargs(
            name,
            num_ctx=num_ctx,
            num_predict=num_predict,
            temperature=temperature,
            keep_alive=keep_alive,
            timeout_s=request.timeout_s,
            reasoning=reasoning,
            seed=request.seed,
        )
        runnable = ChatOllama(**llm_kwargs).with_structured_output(
            schema.model_json_schema(),
            method="json_schema",
            include_raw=True,
        )
        if len(self._runnable_cache) >= _MAX_RUNNABLE_CACHE_SIZE:
            self._runnable_cache.popitem(last=False)
        self._runnable_cache[cache_key] = runnable
        return runnable


def _to_langchain_message(message: LLMChatMessage) -> BaseMessage:
    if message.role == "system":
        return SystemMessage(content=message.content)
    if message.role == "assistant":
        calls = [
            {"id": tc.id, "name": tc.name, "args": dict(tc.arguments), "type": "tool_call"}
            for tc in message.tool_calls
        ]
        return AIMessage(content=message.content, tool_calls=calls)
    if message.role == "tool":
        return ToolMessage(content=message.content, tool_call_id=message.tool_call_id or "")
    return HumanMessage(content=message.content)


def _parse_tool_response(raw: Any, elapsed_ms: float) -> LLMToolResponse:
    raw_content = getattr(raw, "content", "")
    content = raw_content if isinstance(raw_content, str) else ""
    raw_calls = getattr(raw, "tool_calls", None) or ()
    parsed_calls: list[ToolCallItem] = []
    for idx, tc in enumerate(raw_calls, start=1):
        tc_id = str((tc.get("id") if isinstance(tc, dict) else getattr(tc, "id", "")) or f"call_{idx}")
        tc_name = str(tc.get("name") if isinstance(tc, dict) else getattr(tc, "name", ""))
        raw_args = tc.get("args") if isinstance(tc, dict) else getattr(tc, "args", None)
        if raw_args is None and not isinstance(tc, dict):
            raw_args = getattr(tc, "arguments", {})
        if isinstance(raw_args, str):
            try:
                raw_args = json.loads(raw_args)
            except ValueError as exc:
                raise LLMSchemaError("tool call arguments failed JSON parsing") from exc
        if raw_args is None:
            raw_args = {}
        if not isinstance(raw_args, dict) or not tc_name:
            raise LLMSchemaError("tool call payload invalid")
        parsed_calls.append(ToolCallItem(id=tc_id, name=tc_name, arguments=dict(raw_args)))
    usage = _extract_usage(raw, elapsed_ms)
    usage_meta = getattr(raw, "usage_metadata", None)
    out_details = usage_meta.get("output_token_details") if isinstance(usage_meta, dict) else None
    reasoning_tokens = _nonneg_int(
        _first_numeric(out_details.get("reasoning") if isinstance(out_details, dict) else None)
    )
    return LLMToolResponse(
        content=content,
        tool_calls=tuple(parsed_calls),
        input_tokens=usage.prompt_tokens,
        output_tokens=usage.completion_tokens,
        reasoning_tokens=reasoning_tokens,
    )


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
    error = OllamaSchemaError(
        f"structured output failed {schema.__name__} validation", partial_usage=_partial_usage(raw_message)
    )
    error.raw_text = _extract_raw_text(raw_message, result)  # kept so a skipped posting can be explained
    if payload is None:
        error.args = (f"structured output failed {schema.__name__} parsing",)
        raise error
    try:
        validated = schema.model_validate(json.loads(payload) if isinstance(payload, str) else payload)
    except (ValidationError, TypeError, ValueError) as exc:
        error.validation_loc, error.validation_type = _validation_details(exc, schema)
    else:
        return validated, raw_message
    raise error  # outside the handler: the ValidationError (which holds input values) is not chained (G5)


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
