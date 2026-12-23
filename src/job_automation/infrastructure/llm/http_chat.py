"""chat-completions HTTP adapter for NVIDIA Build: one request per call, to the role's own model."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Protocol

import httpx
from pydantic import BaseModel, SecretStr

from job_automation.shared.llm import (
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
    ToolSpec,
    UsageSnapshot,
)


class CloudLLMSettings(Protocol):
    """Settings the adapter reads."""

    llm_timeout_s: float
    llm_max_tokens: int
    llm_temperature: float
    writer_temperature: float
    nvidia_api_key: SecretStr
    nvidia_base_url: str
    nvidia_model: str
    nvidia_writer_model: str
    nvidia_extract_model: str


def _strict_schema(node: object) -> Any:
    """Normalize a Pydantic JSON schema: every property required, no others allowed."""
    if isinstance(node, list):
        return [_strict_schema(item) for item in node]
    if not isinstance(node, dict):
        return node
    # A "title" annotation is a string; a field named "title" under properties is a schema dict and stays.
    out: dict[str, Any] = {
        key: _strict_schema(val) for key, val in node.items() if not (key == "title" and isinstance(val, str))
    }
    if out.get("type") == "object" or "properties" in out:
        if isinstance(out.get("properties"), dict):
            out["required"] = list(out["properties"])
        out["additionalProperties"] = False
    return out


def _strip_json_fences(text: str) -> str:
    lines = text.strip().splitlines()
    if not lines or not lines[0].startswith("```"):
        return text.strip()
    body = lines[1:-1] if len(lines) > 1 and lines[-1].strip() == "```" else lines[1:]
    return "\n".join(body).strip()


def _count(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return 0
    return max(0, int(value))


def _usage(body: object) -> Mapping[str, object]:
    usage = body.get("usage") if isinstance(body, Mapping) else None
    return usage if isinstance(usage, Mapping) else {}


def _error_detail(response: httpx.Response) -> str:
    """The provider's own message as one printable line of at most 160 characters; empty when none."""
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
    cleaned = "".join(" " if ch.isspace() else ch for ch in raw if ch.isprintable() or ch in "\r\n\t")
    return " ".join(cleaned.split())[:160].rstrip()


def _classify_http_error(response: httpx.Response, role: ModelRole) -> LLMError:
    status = response.status_code
    detail = _error_detail(response)
    lowered = detail.casefold()
    if status in (401, 403):
        return LLMError(f"nvidia authentication failed (status {status})")
    if status == 404 or "model_not_found" in lowered or "not found" in lowered:
        return LLMUnsupportedCapability(f"{role} model is unavailable in nvidia")
    if any(token in lowered for token in ("context length", "maximum context", "too many tokens", "context_length")):
        return LLMContextOverflow("nvidia request exceeded context window")
    if status == 429:
        return LLMUnavailable("nvidia rate limit exceeded (status 429)", retry_after=_retry_after(response))
    message = f"nvidia returned error status {status}" + (f": {detail}" if detail else "")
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
        calls = [
            {"id": c.id, "type": "function",
             "function": {"name": c.name, "arguments": json.dumps(c.arguments, ensure_ascii=False)}}
            for c in msg.tool_calls
        ]  # fmt: skip
        return {"role": "assistant", "content": msg.content or None, "tool_calls": calls}
    if msg.role == "tool":
        return {"role": "tool", "tool_call_id": msg.tool_call_id or "", "content": msg.content}
    return {"role": msg.role, "content": msg.content}


def _tool_definition(tool: ToolSpec) -> dict[str, Any]:
    function = {"name": tool.name, "description": tool.description, "parameters": dict(tool.parameters_schema)}
    return {"type": "function", "function": function}


_TRANSPORT_ERRORS = (TimeoutError, httpx.HTTPError, ConnectionError, OSError)


def _transport_error(exc: Exception) -> LLMError:
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return LLMTimeout("nvidia request timed out")
    return LLMUnavailable("nvidia endpoint could not be reached")


def _body(response: httpx.Response, role: ModelRole) -> object:
    if response.status_code >= 400:
        raise _classify_http_error(response, role)
    try:
        return response.json()
    except ValueError:
        pass  # raised below, so the decoder's exception and its input are not chained
    raise LLMSchemaError("Non-JSON response envelope", reason=SchemaFailure.INVALID_ENVELOPE)


class NvidiaLLMAdapter(LLMPort, LLMToolPort):
    """NVIDIA Build `/chat/completions` over httpx."""

    def __init__(
        self,
        settings: CloudLLMSettings,
        role: ModelRole,
        *,
        async_transport: httpx.AsyncBaseTransport | None = None,
        sync_transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._settings = settings
        self._role = role
        self._async_transport = async_transport
        self._sync_transport = sync_transport

    def model_name(self) -> str:
        own = {"MODEL_WRITER": self._settings.nvidia_writer_model, "MODEL_EXTRACT": self._settings.nvidia_extract_model}
        name = own.get(self._role, "").strip() or self._settings.nvidia_model.strip()
        if not name:
            raise LLMUnsupportedCapability("nvidia model is not configured")
        return name

    def _endpoint(self) -> str:
        return self._settings.nvidia_base_url.strip().rstrip("/") + "/chat/completions"

    def _headers(self) -> dict[str, str]:
        key = self._settings.nvidia_api_key.get_secret_value().strip()
        if not key:
            raise LLMUnsupportedCapability("nvidia API key is not configured")
        return {"Authorization": f"Bearer {key}", "Content-Type": "application/json", "Accept": "application/json"}

    def _payload(
        self, request_role: ModelRole, messages: list[dict[str, Any]], temperature: float | None, max_tokens: int | None
    ) -> dict[str, Any]:
        if request_role != self._role:
            raise LLMUnsupportedCapability(f"adapter role {self._role} cannot serve {request_role}")
        if temperature is None:
            writer = self._role == "MODEL_WRITER"
            temperature = self._settings.writer_temperature if writer else self._settings.llm_temperature
        limit = self._settings.llm_max_tokens
        return {
            "model": self.model_name(),
            "messages": messages,
            "temperature": temperature,
            "max_tokens": limit if max_tokens is None else min(max_tokens, limit),
            "stream": False,
        }

    def _structured_payload(self, request: LLMRequest, schema: type[BaseModel]) -> dict[str, Any]:
        """The writer gets a JSON object with the shape in its instructions; the others a strict schema."""
        messages = [{"role": m.role, "content": m.content} for m in request.messages]
        payload = self._payload(request.model_role, messages, request.temperature, request.max_tokens)
        if request.seed is not None:
            payload["seed"] = request.seed
        # NVIDIA reasoning models otherwise spend max_tokens on reasoning and return empty content.
        payload["chat_template_kwargs"] = {"enable_thinking": False}
        shape = _strict_schema(schema.model_json_schema())
        if self._role != "MODEL_WRITER":
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": schema.__name__, "strict": True, "schema": shape},
            }
            return payload
        hint = "Respond with a single valid JSON object matching this schema: " + json.dumps(shape, ensure_ascii=False)
        if messages and messages[0]["role"] == "system":
            messages[0]["content"] += "\n\n" + hint
        else:
            messages.insert(0, {"role": "system", "content": hint})
        payload["response_format"] = {"type": "json_object"}
        return payload

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        payload = self._structured_payload(request, schema)
        failure: LLMError
        try:
            async with httpx.AsyncClient(timeout=request.timeout_s, transport=self._async_transport) as client:
                response = await client.post(self._endpoint(), headers=self._headers(), json=payload)
        except _TRANSPORT_ERRORS as exc:
            failure = _transport_error(exc)
        else:
            body = _body(response, self._role)
            usage = _usage(body)
            try:
                raw_text, parsed = self._parse_completion(body, schema)
            except LLMSchemaError as exc:
                tokens = usage.get("completion_tokens")
                if type(tokens) is int and 0 <= tokens <= payload["max_tokens"]:
                    exc.completion_tokens = tokens
                raise
            return LLMResult(
                request_id=request.request_id, parsed=parsed, model_name=payload["model"], raw_text=raw_text,
                usage=UsageSnapshot(
                    calls=1, prompt_tokens=_count(usage.get("prompt_tokens")),
                    completion_tokens=_count(usage.get("completion_tokens")),
                ),
            )  # fmt: skip
        raise failure  # raised outside the handler so no vendor exception is chained

    def _parse_completion(self, body: object, schema: type[BaseModel]) -> tuple[str, BaseModel]:
        writer = self._role == "MODEL_WRITER"
        raw_text = _completion_text(body, require_finished=writer)
        cleaned = _strip_json_fences(raw_text)
        try:
            # Validate in JSON mode: an array is a valid JSON representation of a tuple.
            parsed = (schema.model_validate_json(cleaned, strict=True, extra="forbid") if writer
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
        if not writer:
            error.raw_text = raw_text
        raise error from None

    def invoke_tools(self, request: LLMToolRequest) -> LLMToolResponse:
        messages = [_to_chat_message(msg) for msg in request.messages]
        payload = self._payload(request.model_role, messages, request.temperature, request.max_tokens)
        payload["tools"] = [_tool_definition(tool) for tool in request.tools]
        failure: LLMError
        try:
            with httpx.Client(timeout=self._settings.llm_timeout_s, transport=self._sync_transport) as client:
                response = client.post(self._endpoint(), headers=self._headers(), json=payload)
        except _TRANSPORT_ERRORS as exc:
            failure = _transport_error(exc)
        else:
            return _parse_tool_response(_body(response, self._role))
        raise failure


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


def _parse_call(index: int, call: object) -> ToolCallItem:
    function = call.get("function") if isinstance(call, Mapping) else None
    if not isinstance(call, Mapping) or not isinstance(function, Mapping):
        raise LLMSchemaError("tool call entry invalid")
    arguments = function.get("arguments", {})
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments) if arguments.strip() else {}
        except ValueError:
            raise LLMSchemaError("tool call arguments failed JSON parsing") from None
    name = str(function.get("name") or "")
    if not isinstance(arguments, dict) or not name:
        raise LLMSchemaError("tool call payload invalid")
    return ToolCallItem(id=str(call.get("id") or f"call_{index}"), name=name, arguments=arguments)


def _parse_tool_response(body: object) -> LLMToolResponse:
    choices = body.get("choices") if isinstance(body, Mapping) else None
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], Mapping):
        raise LLMSchemaError("tool response missing choices")
    message = choices[0].get("message")
    if not isinstance(message, Mapping):
        raise LLMSchemaError("tool response missing message")
    content = message.get("content")
    raw_calls = message.get("tool_calls") or ()
    if not isinstance(raw_calls, list | tuple):
        raise LLMSchemaError("tool_calls must be a list")
    usage = _usage(body)
    return LLMToolResponse(
        content=content if isinstance(content, str) else "",
        tool_calls=tuple(_parse_call(index, call) for index, call in enumerate(raw_calls, start=1)),
        input_tokens=_count(usage.get("prompt_tokens")),
        output_tokens=_count(usage.get("completion_tokens")),
    )
