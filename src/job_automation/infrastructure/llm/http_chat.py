"""NVIDIA Build chat completions: one request per call, to the role's own model."""

from __future__ import annotations

import json
from typing import Any, Protocol

import httpx
from pydantic import BaseModel, SecretStr, ValidationError

from job_automation.shared.llm import (
    LLMError,
    LLMPort,
    LLMRequest,
    LLMResult,
    LLMSchemaError,
    LLMUnavailable,
    ModelRole,
)


class CloudLLMSettings(Protocol):
    """Settings the adapter reads."""

    nvidia_api_key: SecretStr
    nvidia_base_url: str

    def effective_model_name(self, role: ModelRole) -> str: ...


def _strict_schema(node: object) -> Any:
    """A Pydantic JSON schema with every property required and no others allowed."""
    if isinstance(node, list):
        return [_strict_schema(item) for item in node]
    if not isinstance(node, dict):
        return node
    # A "title" annotation is a string; a field named "title" under properties is a schema dict and stays.
    out = {k: _strict_schema(v) for k, v in node.items() if not (k == "title" and isinstance(v, str))}
    if out.get("type") == "object" or "properties" in out:
        if "properties" in out:
            out["required"] = list(out["properties"])
        out["additionalProperties"] = False
    return out


def _refused(status: int) -> LLMError:
    """The provider's own words are never repeated: they may echo the request."""
    busy = status == 429 or status >= 500
    return (LLMUnavailable if busy else LLMError)(f"llm:nvidia_status_{status}")


def _content(body: object) -> str:
    """The finished answer text of a response envelope."""
    try:
        first = body["choices"][0]  # type: ignore[index]
        finish, message = first.get("finish_reason"), first["message"]
        content, refusal = message.get("content"), message.get("refusal")
    except (LookupError, TypeError, AttributeError):
        finish, content, refusal = "invalid", None, None  # raised below, so no response text is chained
    if finish == "length":
        raise LLMSchemaError("output_length")
    if finish == "content_filter" or refusal:
        raise LLMSchemaError("refusal")
    if finish not in (None, "stop") or not isinstance(content, str | None):
        raise LLMSchemaError("invalid_envelope")
    if not content or not content.strip():
        raise LLMSchemaError("empty_content")
    return content


def _parse(body: object, schema: type[BaseModel], *, writer: bool) -> BaseModel:
    text = _content(body).strip()
    if text.startswith("```"):
        text = text.partition("\n")[2].removesuffix("```").strip()
    try:
        # JSON mode: an array is a valid JSON representation of a tuple. The writer's answer is held strictly.
        return schema.model_validate_json(text, strict=writer or None, extra="forbid" if writer else None)
    except ValidationError as exc:
        invalid = exc.errors(include_input=False, include_url=False)[0]["type"] == "json_invalid"
        reason = "invalid_json" if invalid else "schema_mismatch"
    # Raised outside the handler, so no validation error or its input is chained.
    raise LLMSchemaError(reason)


class NvidiaLLMAdapter(LLMPort):
    """NVIDIA Build ``/chat/completions`` over httpx."""

    def __init__(
        self, settings: CloudLLMSettings, role: ModelRole, *, async_transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._settings = settings
        self._role = role
        self._async_transport = async_transport

    def _payload(self, request: LLMRequest, schema: type[BaseModel]) -> dict[str, Any]:
        """The writer gets a JSON object with the shape in its instructions; the others a strict schema."""
        settings, writer = self._settings, self._role == "MODEL_WRITER"
        if request.model_role != self._role:
            raise LLMError("llm:wrong_role")
        model = settings.effective_model_name(self._role)
        if not model:
            raise LLMError("llm:no_model")
        messages = [{"role": m.role, "content": m.content} for m in request.messages]
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": request.temperature,
            "max_tokens": request.max_tokens,
            "stream": False,
            # Reasoning models otherwise spend max_tokens on reasoning and return empty content.
            "chat_template_kwargs": {"enable_thinking": False},
        }
        shape = _strict_schema(schema.model_json_schema())
        if not writer:
            named = {"name": schema.__name__, "strict": True, "schema": shape}
            payload["response_format"] = {"type": "json_schema", "json_schema": named}
            return payload
        hint = "Respond with a single valid JSON object matching this schema: " + json.dumps(shape, ensure_ascii=False)
        messages[0]["content"] += "\n\n" + hint
        payload["response_format"] = {"type": "json_object"}
        return payload

    async def _post(self, payload: dict[str, Any], timeout_s: float) -> httpx.Response:
        key = self._settings.nvidia_api_key.get_secret_value().strip()
        if not key:
            raise LLMError("llm:no_key")
        url = self._settings.nvidia_base_url.strip().rstrip("/") + "/chat/completions"
        failure: LLMError
        try:
            async with httpx.AsyncClient(timeout=timeout_s, transport=self._async_transport) as client:
                return await client.post(url, headers={"Authorization": f"Bearer {key}"}, json=payload)
        except (TimeoutError, httpx.TimeoutException):
            failure = LLMError("llm:timed_out")
        except (httpx.HTTPError, OSError):
            failure = LLMUnavailable("llm:not_reached")
        raise failure  # raised outside the handler so no vendor exception is chained

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        payload = self._payload(request, schema)
        response = await self._post(payload, request.timeout_s)
        if response.status_code >= 400:
            raise _refused(response.status_code)
        try:
            body = response.json()
        except ValueError:
            body = None  # reported as an invalid envelope, without the decoder's exception and input
        usage = body.get("usage") if isinstance(body, dict) else None
        usage = usage if isinstance(usage, dict) else {}
        return LLMResult(
            parsed=_parse(body, schema, writer=self._role == "MODEL_WRITER"),
            prompt_tokens=usage.get("prompt_tokens") or 0, completion_tokens=usage.get("completion_tokens") or 0,
        )
