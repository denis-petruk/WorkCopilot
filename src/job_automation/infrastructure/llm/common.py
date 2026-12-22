"""What the model adapters share: tool definitions, error detail text, token usage and the role's temperature."""

from __future__ import annotations

import math
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel

from job_automation.shared.llm import (
    LLMPort,
    LLMRequest,
    LLMSchemaError,
    LLMTimeout,
    LLMUnsupportedCapability,
    ModelRole,
    ToolCallItem,
    ToolSpec,
    UsageSnapshot,
)

MAX_DETAIL_CHARS = 160
_T = TypeVar("_T", bound=BaseModel)


class TemperatureSettings(Protocol):
    @property
    def ollama_temperature(self) -> float: ...
    @property
    def writer_temperature(self) -> float: ...


def role_temperature(settings: TemperatureSettings, role: ModelRole) -> float:
    return settings.writer_temperature if role == "MODEL_WRITER" else settings.ollama_temperature


async def invoke_as(llm: LLMPort, request: LLMRequest, schema: type[_T], invalid: str) -> _T:
    """One call whose answer must already be a ``schema`` instance."""
    result = await llm.invoke(request, schema)
    if not isinstance(result.parsed, schema):
        raise LLMSchemaError(invalid)
    return result.parsed


def require_role(adapter_role: ModelRole, request_role: ModelRole) -> None:
    if request_role != adapter_role:
        raise LLMUnsupportedCapability(f"adapter role {adapter_role} cannot serve {request_role}")


def timed_out(source: str) -> LLMTimeout:
    return LLMTimeout(f"{source} request timed out")


def clean_detail(raw: str) -> str:
    """One line, control characters stripped, at most 160 characters; empty when none."""
    cleaned = "".join(" " if ch in "\r\n\t" else ch for ch in raw if ch in "\r\n\t" or ch.isprintable())
    return " ".join(cleaned.split())[:MAX_DETAIL_CHARS].rstrip()


def tool_definitions(tools: tuple[ToolSpec, ...]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": dict(tool.parameters_schema),
            },
        }
        for tool in tools
    ]


def tool_call(call_id: str, name: str, arguments: object) -> ToolCallItem:
    if not isinstance(arguments, dict) or not name:
        raise LLMSchemaError("tool call payload invalid")
    return ToolCallItem(id=call_id, name=name, arguments=dict(arguments))


def first_number(*values: object) -> int | float | None:
    for value in values:
        if not isinstance(value, bool) and isinstance(value, int | float) and math.isfinite(float(value)):
            return value
    return None


def count(*values: object) -> int:
    """The first finite number as a non-negative int, else 0."""
    value = first_number(*values)
    return max(0, int(value)) if value is not None else 0


def usage_snapshot(
    prompt_tokens: int,
    completion_tokens: int,
    cached: int | None,
    *,
    inference_ms: float,
    prompt_eval_ms: float | None = None,
) -> UsageSnapshot:
    """One call's usage; ``cached`` is None when the provider did not report cached tokens."""
    return UsageSnapshot(
        calls=1,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cached_prompt_tokens=cached or 0,
        cached_tokens_available=cached is not None,
        fresh_prompt_tokens=None if cached is None else max(0, prompt_tokens - cached),
        reported_cache_hit_ratio=(
            round(min(1.0, max(0.0, cached / prompt_tokens)), 4) if cached is not None and prompt_tokens > 0 else None
        ),
        prompt_eval_duration_ms=prompt_eval_ms or 0.0,
        prompt_eval_duration_available=prompt_eval_ms is not None,
        inference_duration_ms=inference_ms,
    )
