"""chat-completions HTTP LLM adapters for NVIDIA Build and Groq."""

from __future__ import annotations

import asyncio
import json
import math
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Literal, Protocol

import httpx
from pydantic import BaseModel, SecretStr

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
    LLMUnavailable,
    LLMUnsupportedCapability,
    ModelRole,
    SchemaFailure,
    ToolCallItem,
    UsageSnapshot,
)
from job_automation.shared.llm_trace import AttemptBoundaryError, PostingAttempts


class _MeteredDispatch(httpx.AsyncBaseTransport):
    """Charge immediately before the transport attempt, after request preparation and auth."""

    def __init__(self, inner: httpx.AsyncBaseTransport, attempts: PostingAttempts) -> None:
        self.inner, self.attempts = inner, attempts

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.attempts.charge()
        return await self.inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self.inner.aclose()


CloudProvider = Literal["nvidia", "groq"]
_MAX_DETAIL_CHARS = 160


class CloudLLMSettings(Protocol):
    """Settings required by NVIDIA and Groq chat-completions adapters."""

    @property
    def llm_timeout_s(self) -> float: ...
    @property
    def ollama_num_predict(self) -> int: ...
    @property
    def ollama_temperature(self) -> float: ...
    @property
    def writer_temperature(self) -> float: ...
    @property
    def nvidia_api_key(self) -> SecretStr: ...
    @property
    def nvidia_base_url(self) -> str: ...
    @property
    def nvidia_model(self) -> str: ...
    @property
    def nvidia_writer_model(self) -> str: ...
    @property
    def nvidia_extract_model(self) -> str: ...
    @property
    def groq_api_key(self) -> SecretStr: ...
    @property
    def groq_base_url(self) -> str: ...
    @property
    def groq_model(self) -> str: ...


def _strict_schema(node: object) -> Any:
    """Normalize a Pydantic JSON schema for strict chat-completions json_schema responses."""
    if isinstance(node, list):
        return [_strict_schema(item) for item in node]
    if not isinstance(node, dict):
        return node
    # A "title" annotation is a string; a field named "title" under properties is a schema dict and stays.
    out: dict[str, Any] = {
        key: _strict_schema(val) for key, val in node.items() if not (key == "title" and isinstance(val, str))
    }
    if out.get("type") == "object" or "properties" in out:
        props = out.get("properties")
        if isinstance(props, dict):
            out["required"] = list(props.keys())
        out["additionalProperties"] = False
    return out


def _strip_json_fences(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        return "\n".join(lines).strip()
    return stripped


def _nonneg_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return 0
    if not math.isfinite(float(value)):
        return 0
    return max(0, int(value))


def _extract_usage(body: Mapping[str, Any], elapsed_ms: float) -> UsageSnapshot:
    usage = body.get("usage")
    if not isinstance(usage, Mapping):
        return UsageSnapshot(calls=1, inference_duration_ms=round(elapsed_ms, 2))
    prompt_tokens = _nonneg_int(usage.get("prompt_tokens"))
    completion_tokens = _nonneg_int(usage.get("completion_tokens"))
    prompt_details = usage.get("prompt_tokens_details")
    raw_cached = prompt_details.get("cached_tokens") if isinstance(prompt_details, Mapping) else None
    cached_available = not isinstance(raw_cached, bool) and isinstance(raw_cached, int | float)
    cached_tokens = _nonneg_int(raw_cached)
    return UsageSnapshot(
        calls=1,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cached_prompt_tokens=cached_tokens,
        cached_tokens_available=cached_available,
        fresh_prompt_tokens=max(0, prompt_tokens - cached_tokens) if cached_available else None,
        reported_cache_hit_ratio=(
            round(min(1.0, max(0.0, cached_tokens / prompt_tokens)), 4)
            if cached_available and prompt_tokens > 0
            else None
        ),
        inference_duration_ms=round(elapsed_ms, 2),
    )


def _safe_error_detail(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return ""
    if not isinstance(payload, Mapping):
        return ""
    err = payload.get("error")
    raw = err.get("message") if isinstance(err, Mapping) else payload.get("detail")
    if not isinstance(raw, str):
        return ""
    cleaned = "".join(" " if ch in "\r\n\t" else ch for ch in raw if ch in "\r\n\t" or ch.isprintable())
    return " ".join(cleaned.split())[:_MAX_DETAIL_CHARS].rstrip()


def _classify_http_error(
    provider: CloudProvider, response: httpx.Response, role: ModelRole, *, include_detail: bool = True
) -> LLMError:
    status = response.status_code
    detail = _safe_error_detail(response)
    lowered = detail.casefold()
    if status in (401, 403):
        return LLMError(f"{provider} authentication failed (status {status})")
    if status == 404 or "model_not_found" in lowered or "not found" in lowered:
        return LLMUnsupportedCapability(f"{role} model is unavailable in {provider}")
    if any(token in lowered for token in ("context length", "maximum context", "too many tokens", "context_length")):
        return LLMContextOverflow(f"{provider} request exceeded context window")
    if status == 429:
        return LLMUnavailable(f"{provider} rate limit exceeded (status 429)", retry_after=_retry_after(response))
    message = f"{provider} returned error status {status}"
    if detail and include_detail:
        message = f"{message}: {detail}"
    if status >= 500:
        return LLMUnavailable(message, retry_after=_retry_after(response))
    return LLMError(message)


def _retry_after(response: httpx.Response) -> float | None:
    """``Retry-After`` as seconds from now (number or HTTP date); None when absent or unreadable."""
    raw = response.headers.get("Retry-After", "").strip()
    if raw.isascii() and raw.isdigit():
        return float(raw)
    try:
        when = parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max((when - datetime.now(UTC)).total_seconds(), 0.0)


def _to_chat_message(msg: LLMChatMessage) -> dict[str, Any]:
    if msg.role == "assistant" and msg.tool_calls:
        return {
            "role": "assistant",
            "content": msg.content or None,
            "tool_calls": [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {"name": tc.name, "arguments": json.dumps(tc.arguments, ensure_ascii=False)},
                }
                for tc in msg.tool_calls
            ],
        }
    if msg.role == "tool":
        return {"role": "tool", "tool_call_id": msg.tool_call_id or "", "content": msg.content}
    return {"role": msg.role, "content": msg.content}


class HttpChatLLMAdapter(LLMPort, LLMToolPort):
    """chat-completions `/chat/completions` adapter over httpx for NVIDIA and Groq."""

    def __init__(
        self,
        settings: CloudLLMSettings,
        role: ModelRole,
        *,
        provider: CloudProvider,
        async_transport: httpx.AsyncBaseTransport | None = None,
        sync_transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._settings = settings
        self._role = role
        self._provider = provider
        self._async_transport = async_transport
        self._sync_transport = sync_transport
        self._attempts: PostingAttempts | None = None

    def _endpoint(self) -> str:
        base = self._settings.nvidia_base_url if self._provider == "nvidia" else self._settings.groq_base_url
        return base.strip().rstrip("/") + "/chat/completions"

    def _api_key(self) -> str:
        secret = self._settings.nvidia_api_key if self._provider == "nvidia" else self._settings.groq_api_key
        key = secret.get_secret_value().strip()
        if not key:
            raise LLMUnsupportedCapability(f"{self._provider} API key is not configured")
        return key

    def _base_model(self) -> str:
        raw = self._settings.nvidia_model if self._provider == "nvidia" else self._settings.groq_model
        return raw.strip()

    def model_name(self) -> str:
        chosen = ""
        if self._provider == "nvidia" and self._role == "MODEL_WRITER":
            chosen = self._settings.nvidia_writer_model.strip()
        elif self._provider == "nvidia" and self._role == "MODEL_EXTRACT":
            chosen = self._settings.nvidia_extract_model.strip()
        name = chosen or self._base_model()
        if not name:
            raise LLMUnsupportedCapability(f"{self._provider} model is not configured")
        return name

    def temperature(self) -> float:
        return (
            self._settings.writer_temperature
            if self._role == "MODEL_WRITER"
            else self._settings.ollama_temperature
        )

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._api_key()}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def _build_structured_payload(
        self,
        name: str,
        request: LLMRequest,
        schema: type[BaseModel],
        *,
        use_strict_schema: bool,
    ) -> dict[str, Any]:
        messages = [{"role": msg.role, "content": msg.content} for msg in request.resolved_messages()]
        if not use_strict_schema:
            shape = schema.model_json_schema()
            writer_json = self._provider == "nvidia" and self._role == "MODEL_WRITER"
            if writer_json:
                shape = _strict_schema(shape)
            hint = "Respond with a single valid JSON object matching this schema: " + json.dumps(
                shape, ensure_ascii=False,
            )
            if writer_json and messages and messages[0]["role"] == "system":
                messages[0]["content"] += "\n\n" + hint
            else:
                messages.insert(0, {"role": "system", "content": hint})
        max_tokens = min(request.max_tokens, self._settings.ollama_num_predict)
        temperature = self.temperature() if request.temperature is None else request.temperature
        payload: dict[str, Any] = {
            "model": name,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        if request.seed is not None:
            payload["seed"] = request.seed
        if self._provider == "nvidia":
            # NVIDIA reasoning models otherwise spend max_tokens on reasoning and return empty content.
            payload["chat_template_kwargs"] = {"enable_thinking": False}
        if use_strict_schema:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": schema.__name__,
                    "strict": True,
                    "schema": _strict_schema(schema.model_json_schema()),
                },
            }
        else:
            payload["response_format"] = {"type": "json_object"}
        return payload

    async def _post_async(self, payload: dict[str, Any], timeout_s: float) -> httpx.Response:
        transport = self._async_transport
        if self._attempts is not None:
            transport = _MeteredDispatch(transport or httpx.AsyncHTTPTransport(), self._attempts)
        async with httpx.AsyncClient(timeout=timeout_s, transport=transport) as client:
            return await client.post(self._endpoint(), headers=self._headers(), json=payload)

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        if request.model_role != self._role:
            raise LLMUnsupportedCapability(f"adapter role {self._role} cannot serve {request.model_role}")
        name = self.model_name()
        nvidia_writer = self._provider == "nvidia" and self._role == "MODEL_WRITER"
        payload = self._build_structured_payload(name, request, schema, use_strict_schema=not nvidia_writer)
        started = time.perf_counter()
        mapped: LLMError | None = None
        response: httpx.Response | None = None
        try:
            response = await self._post_async(payload, request.timeout_s)
            base = self._base_model()
            if name != base and base and (response.status_code in (403, 404) or response.status_code >= 500):
                name = base  # the role's own model is unavailable: the base model answers instead
                payload = payload | {"model": name}
                response = await self._post_async(payload, request.timeout_s)
            if (not nvidia_writer and response.status_code == 400
                    and "response_format" in _safe_error_detail(response).casefold()):
                fallback = self._build_structured_payload(name, request, schema, use_strict_schema=False)
                response = await self._post_async(fallback, request.timeout_s)
        except (asyncio.CancelledError, LLMCancelled, LLMError):
            raise
        except (TimeoutError, httpx.TimeoutException):
            mapped = LLMTimeout(f"{self._provider} request timed out")
        except (httpx.HTTPError, ConnectionError, OSError):
            mapped = LLMUnavailable(f"{self._provider} endpoint could not be reached")
        if mapped is not None:
            raise mapped
        assert response is not None
        if response.status_code >= 400:
            raise _classify_http_error(self._provider, response, self._role, include_detail=self._attempts is None)
        elapsed_ms = max(0.0, (time.perf_counter() - started) * 1000.0)
        try:
            body = response.json()
        except ValueError:
            mapped = LLMSchemaError("Non-JSON response envelope", reason=SchemaFailure.INVALID_ENVELOPE)
        if mapped is not None:
            raise mapped
        try:
            raw_text, parsed = self._parse_completion(body, schema, nvidia_writer)
        except LLMSchemaError as exc:
            usage = body.get("usage") if isinstance(body, Mapping) else None
            count = usage.get("completion_tokens") if isinstance(usage, Mapping) else None
            if type(count) is int and 0 <= count <= payload["max_tokens"]:
                exc.completion_tokens = count
            raise
        return LLMResult(
            request_id=request.request_id,
            parsed=parsed,
            model_name=name,
            usage=_extract_usage(body, elapsed_ms),
            raw_text=raw_text,
        )

    def _parse_completion(
        self, body: object, schema: type[BaseModel], nvidia_writer: bool,
    ) -> tuple[str, BaseModel]:
        raw_text = _completion_text(body, require_finished=nvidia_writer)
        cleaned = _strip_json_fences(raw_text)
        try:
            # Validate in JSON mode: an array is a valid JSON representation of a tuple.
            parsed = (schema.model_validate_json(cleaned, strict=True, extra="forbid") if nvidia_writer
                      else schema.model_validate(json.loads(cleaned)))
        except (ValueError, TypeError):
            # Only re-parse on failure to classify it without retaining validation errors or their input.
            try:
                json.loads(cleaned)
            except ValueError:
                failure = SchemaFailure.INVALID_JSON
            else:
                failure = SchemaFailure.SCHEMA_MISMATCH
        else:
            return raw_text, parsed
        error = LLMSchemaError(f"structured output failed {schema.__name__} validation", reason=failure)
        if self._role != "MODEL_WRITER":
            error.raw_text = raw_text
        raise error from None

    def invoke_tools(self, request: LLMToolRequest) -> LLMToolResponse:
        if self._attempts is not None:
            raise AttemptBoundaryError("run:tools_not_permitted")
        if request.model_role != self._role:
            raise LLMUnsupportedCapability(f"adapter role {self._role} cannot serve {request.model_role}")
        name = self.model_name()
        max_tokens = (
            min(request.max_tokens, self._settings.ollama_num_predict)
            if request.max_tokens is not None
            else self._settings.ollama_num_predict
        )
        temperature = self.temperature() if request.temperature is None else request.temperature
        payload: dict[str, Any] = {
            "model": name,
            "messages": [_to_chat_message(msg) for msg in request.messages],
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": tool.name,
                        "description": tool.description,
                        "parameters": dict(tool.parameters_schema),
                    },
                }
                for tool in request.tools
            ],
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        started = time.perf_counter()
        mapped: LLMError | None = None
        response: httpx.Response | None = None
        try:
            with httpx.Client(timeout=self._settings.llm_timeout_s, transport=self._sync_transport) as client:
                response = client.post(self._endpoint(), headers=self._headers(), json=payload)
        except (LLMCancelled, LLMError):
            raise
        except (TimeoutError, httpx.TimeoutException):
            mapped = LLMTimeout(f"{self._provider} request timed out")
        except (httpx.HTTPError, ConnectionError, OSError):
            mapped = LLMUnavailable(f"{self._provider} endpoint could not be reached")
        if mapped is not None:
            raise mapped
        assert response is not None
        if response.status_code >= 400:
            raise _classify_http_error(self._provider, response, self._role)
        elapsed_ms = max(0.0, (time.perf_counter() - started) * 1000.0)
        try:
            body = response.json()
        except ValueError:
            raise LLMSchemaError(f"{self._provider} returned non-JSON tool response") from None
        if not isinstance(body, Mapping):
            raise LLMSchemaError(f"{self._provider} returned invalid tool response envelope")
        return _parse_tool_response(body, elapsed_ms)


def _completion_text(body: object, *, require_finished: bool) -> str:
    choices = body.get("choices") if isinstance(body, Mapping) else None
    first = choices[0] if isinstance(choices, list) and choices else None
    if not isinstance(first, Mapping):
        raise LLMSchemaError("Invalid choices", reason=SchemaFailure.INVALID_ENVELOPE)
    finish = first.get("finish_reason")
    if require_finished and finish == "length":
        raise LLMSchemaError("Completion hit output limit", reason=SchemaFailure.OUTPUT_LENGTH)
    message = first.get("message")
    if not isinstance(message, Mapping):
        raise LLMSchemaError("Missing completion message", reason=SchemaFailure.INVALID_ENVELOPE)
    if require_finished and (finish == "content_filter" or message.get("refusal")):
        raise LLMSchemaError("Completion refused", reason=SchemaFailure.REFUSAL)
    if require_finished and finish is not None and finish != "stop":
        raise LLMSchemaError("Unexpected completion stop", reason=SchemaFailure.INVALID_ENVELOPE)
    content = message.get("content")
    if content is not None and not isinstance(content, str):
        raise LLMSchemaError("Unsupported content shape", reason=SchemaFailure.INVALID_ENVELOPE)
    if not content or not content.strip():
        raise LLMSchemaError("No final text content", reason=SchemaFailure.EMPTY_CONTENT)
    return content


def _parse_tool_response(body: Mapping[str, Any], elapsed_ms: float) -> LLMToolResponse:
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], Mapping):
        raise LLMSchemaError("tool response missing choices")
    message = choices[0].get("message")
    if not isinstance(message, Mapping):
        raise LLMSchemaError("tool response missing message")
    raw_content = message.get("content")
    content = raw_content if isinstance(raw_content, str) else ""
    raw_calls = message.get("tool_calls") or ()
    parsed_calls: list[ToolCallItem] = []
    if not isinstance(raw_calls, list | tuple):
        raise LLMSchemaError("tool_calls must be a list")
    for idx, tc in enumerate(raw_calls, start=1):
        if not isinstance(tc, Mapping):
            raise LLMSchemaError("tool call entry invalid")
        tc_id = str(tc.get("id") or f"call_{idx}")
        fn = tc.get("function")
        if not isinstance(fn, Mapping):
            raise LLMSchemaError("tool call missing function")
        tc_name = str(fn.get("name") or "")
        raw_args = fn.get("arguments", {})
        if isinstance(raw_args, str):
            try:
                raw_args = json.loads(raw_args) if raw_args.strip() else {}
            except ValueError:
                raise LLMSchemaError("tool call arguments failed JSON parsing") from None
        if not isinstance(raw_args, dict) or not tc_name:
            raise LLMSchemaError("tool call payload invalid")
        parsed_calls.append(ToolCallItem(id=tc_id, name=tc_name, arguments=dict(raw_args)))
    usage = _extract_usage(body, elapsed_ms)
    raw_usage = body.get("usage")
    comp_details = raw_usage.get("completion_tokens_details") if isinstance(raw_usage, Mapping) else None
    reasoning_tokens = _nonneg_int(
        comp_details.get("reasoning_tokens") if isinstance(comp_details, Mapping) else None
    )
    return LLMToolResponse(
        content=content,
        tool_calls=tuple(parsed_calls),
        input_tokens=usage.prompt_tokens,
        output_tokens=usage.completion_tokens,
        reasoning_tokens=reasoning_tokens,
    )


class NvidiaLLMAdapter(HttpChatLLMAdapter):
    """NVIDIA Build chat-completions adapter."""

    def __init__(
        self,
        settings: CloudLLMSettings,
        role: ModelRole,
        *,
        async_transport: httpx.AsyncBaseTransport | None = None,
        sync_transport: httpx.BaseTransport | None = None,
        attempts: PostingAttempts | None = None,
    ) -> None:
        super().__init__(
            settings,
            role,
            provider="nvidia",
            async_transport=async_transport,
            sync_transport=sync_transport,
        )
        self._attempts = attempts


class GroqLLMAdapter(HttpChatLLMAdapter):
    """Groq chat-completions adapter."""

    def __init__(
        self,
        settings: CloudLLMSettings,
        role: ModelRole,
        *,
        async_transport: httpx.AsyncBaseTransport | None = None,
        sync_transport: httpx.BaseTransport | None = None,
    ) -> None:
        super().__init__(
            settings,
            role,
            provider="groq",
            async_transport=async_transport,
            sync_transport=sync_transport,
        )
