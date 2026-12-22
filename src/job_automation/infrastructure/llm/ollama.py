"""ChatOllama structured-output adapter; configuration comes only from the injected settings."""

from __future__ import annotations

import json
import time
from collections import OrderedDict
from collections.abc import Callable, Hashable, Mapping
from typing import Any, Protocol, TypeVar

import httpx
import ollama
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_ollama import ChatOllama
from pydantic import BaseModel, ValidationError

from job_automation.infrastructure.llm.common import (
    clean_detail,
    count,
    first_number,
    require_role,
    role_temperature,
    timed_out,
    tool_call,
    tool_definitions,
    usage_snapshot,
)
from job_automation.shared.llm import (
    LLMChatMessage,
    LLMContextOverflow,
    LLMError,
    LLMPort,
    LLMRequest,
    LLMResult,
    LLMSchemaError,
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
_TRANSPORT_ERRORS = (TimeoutError, ollama.RequestError, ollama.ResponseError, httpx.HTTPError, ConnectionError, OSError)
_Key = TypeVar("_Key", bound=Hashable)


def _transport_error(exc: Exception, role: ModelRole) -> LLMError:
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return timed_out("local Ollama")
    if isinstance(exc, ollama.ResponseError):
        return _classify_ollama_response_error(exc, role)
    return OllamaCallError("local Ollama endpoint could not be reached")


def _cached(cache: OrderedDict[_Key, Any], key: _Key, build: Callable[[], Any]) -> Any:
    """Least recently used, bounded."""
    if (found := cache.get(key)) is not None:
        cache.move_to_end(key)
        return found
    built = build()
    if len(cache) >= _MAX_RUNNABLE_CACHE_SIZE:
        cache.popitem(last=False)
    cache[key] = built
    return built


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
        self._runnable_cache: OrderedDict[tuple[str, type[BaseModel]], Any] = OrderedDict()
        self._tool_cache: OrderedDict[tuple[str, str], Any] = OrderedDict()

    def model_name(self) -> str:
        raw_name = getattr(self._settings, _MODEL_FIELDS[self._role])
        name = raw_name.strip() if isinstance(raw_name, str) else ""
        if not name:
            raise LLMUnsupportedCapability(f"{self._role} is not configured")
        return name

    def temperature(self) -> float:
        return role_temperature(self._settings, self._role)

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        require_role(self._role, request.model_role)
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
        except _TRANSPORT_ERRORS as exc:
            mapped = _transport_error(exc, self._role)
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
        require_role(self._role, request.model_role)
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
        except _TRANSPORT_ERRORS as exc:
            mapped = _transport_error(exc, self._role)
        if mapped is not None:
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
        num_predict = self._settings.ollama_num_predict
        if request.max_tokens is not None:
            num_predict = min(request.max_tokens, num_predict)
        options = self._chat_ollama_kwargs(
            name,
            num_ctx=self._settings.llm_num_ctx,
            num_predict=num_predict,
            temperature=self.temperature() if request.temperature is None else request.temperature,
            keep_alive=self._settings.ollama_keep_alive,
            timeout_s=float(getattr(self._settings, "llm_timeout_s", 180.0)),
            reasoning=self._settings.ollama_reasoning,
        )
        tools = tool_definitions(request.tools)
        key = (repr(options), json.dumps(tools, sort_keys=True))
        return _cached(self._tool_cache, key, lambda: ChatOllama(**options).bind_tools(tools))

    def _build_runnable(self, name: str, schema: type[BaseModel], request: LLMRequest) -> Any:
        options = self._chat_ollama_kwargs(
            name,
            num_ctx=min(self._settings.llm_num_ctx, request.context_limit),
            num_predict=min(request.max_tokens, self._settings.ollama_num_predict),
            temperature=self.temperature() if request.temperature is None else request.temperature,
            keep_alive=self._settings.ollama_keep_alive,
            timeout_s=request.timeout_s,
            reasoning=self._settings.ollama_reasoning,
            seed=request.seed,
        )
        return _cached(
            self._runnable_cache,
            (repr(options), schema),
            lambda: ChatOllama(**options).with_structured_output(
                schema.model_json_schema(), method="json_schema", include_raw=True
            ),
        )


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


def _parse_call(index: int, call: Any) -> ToolCallItem:
    """LangChain gives a dict; a test double or older client may give an object."""
    is_dict = isinstance(call, dict)

    def field(name: str, default: object = None) -> Any:
        return call.get(name, default) if is_dict else getattr(call, name, default)

    arguments = field("args")
    if arguments is None and not is_dict:
        arguments = field("arguments", {})
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError as exc:
            raise LLMSchemaError("tool call arguments failed JSON parsing") from exc
    call_id = str(field("id", "") or f"call_{index}")
    return tool_call(call_id, str(field("name", None if is_dict else "")), {} if arguments is None else arguments)


def _parse_tool_response(raw: Any, elapsed_ms: float) -> LLMToolResponse:
    content = getattr(raw, "content", "")
    raw_calls = getattr(raw, "tool_calls", None) or ()
    calls = tuple(_parse_call(index, call) for index, call in enumerate(raw_calls, start=1))
    usage = _extract_usage(raw, elapsed_ms)
    usage_meta = getattr(raw, "usage_metadata", None)
    details = usage_meta.get("output_token_details") if isinstance(usage_meta, dict) else None
    return LLMToolResponse(
        content=content if isinstance(content, str) else "",
        tool_calls=calls,
        input_tokens=usage.prompt_tokens,
        output_tokens=usage.completion_tokens,
        reasoning_tokens=count(details.get("reasoning") if isinstance(details, dict) else None),
    )


def _classify_ollama_response_error(exc: ollama.ResponseError, role: ModelRole) -> LLMError:
    message = str(exc).casefold()
    if exc.status_code == 404 or "not found" in message:
        return LLMUnsupportedCapability(f"{role} model is unavailable in Ollama")
    if "context" in message and any(
        token in message for token in ("length", "overflow", "exceed", "too long")
    ):
        return LLMContextOverflow("local Ollama request exceeded context window")
    detail = clean_detail(str(exc))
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


def _ns_to_ms(ns: int | float) -> float:
    return max(0.0, round(float(ns) / 1_000_000.0, 2))


def _extract_usage(raw: Any, elapsed_ms: float) -> UsageSnapshot:
    meta = getattr(raw, "response_metadata", None)
    usage = getattr(raw, "usage_metadata", None)
    metadata = meta if isinstance(meta, dict) else {}
    usage_metadata = usage if isinstance(usage, dict) else {}
    input_details = usage_metadata.get("input_token_details")
    cached = first_number(
        metadata.get("prompt_eval_cached_count"),
        input_details.get("cache_read") if isinstance(input_details, dict) else None,
    )
    eval_ns = first_number(metadata.get("prompt_eval_duration"))
    total_ns = first_number(metadata.get("total_duration"))
    return usage_snapshot(
        count(metadata.get("prompt_eval_count"), usage_metadata.get("input_tokens")),
        count(metadata.get("eval_count"), usage_metadata.get("output_tokens")),
        None if cached is None else count(cached),
        inference_ms=_ns_to_ms(total_ns) if total_ns is not None else round(elapsed_ms, 2),
        prompt_eval_ms=None if eval_ns is None else _ns_to_ms(eval_ns),
    )
