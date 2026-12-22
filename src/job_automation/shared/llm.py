"""Shared LLM contracts consumed by extraction and implemented by Ollama."""

from __future__ import annotations

import copy
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from enum import IntEnum, StrEnum
from typing import Literal, Protocol, TypeVar, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, StrictInt, ValidationError, model_validator

from job_automation.shared.errors import DomainError
from job_automation.shared.ids import RequestId

ModelRole = Literal["MODEL_EXTRACT", "MODEL_WRITER", "MODEL_FORM"]
MessageRole = Literal["system", "user", "assistant"]


class LLMPriority(IntEnum):
    """Fixed priority order; lower values run first."""

    APPLICATION = 0
    TAILORING = 1
    ANALYZER = 2


class LLMMessage(BaseModel):
    """One role-scoped message block; cacheable blocks form the reusable prefix."""

    model_config = ConfigDict(extra="forbid")

    role: MessageRole
    content: str
    cacheable: bool = False


class UsageSnapshot(BaseModel):
    """Run-local provider usage telemetry."""
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_prompt_tokens: int = 0
    prompt_eval_duration_ms: float = 0.0
    cached_tokens_available: bool = False
    fresh_prompt_tokens: int | None = None
    reported_cache_hit_ratio: float | None = None
    prompt_eval_duration_available: bool = False
    ttft_ms: float | None = None
    inference_duration_ms: float | None = None
    estimated_cost_usd: float | None = None


class LLMRequest(BaseModel):
    """One structured-output request."""

    model_config = ConfigDict(extra="forbid")

    request_id: RequestId
    prompt: str = ""
    messages: tuple[LLMMessage, ...] = ()
    cache_key: str | None = None
    schema_name: str
    model_role: ModelRole
    priority: LLMPriority
    max_tokens: int = Field(gt=0)
    timeout_s: float = Field(gt=0)
    context_limit: int = Field(default=8192, ge=1)
    seed: StrictInt | None = None
    temperature: float | None = None  # overrides the adapter's configured temperature for this request
    stream_ttft: bool = False
    trace_meta: dict[str, int] = Field(default_factory=dict)  # int-only counts forwarded to traces; no PII
    # post-result hook for trace counts; never part of cache_key, request_id or any dump
    result_meta: Callable[[object], Mapping[str, int]] | None = Field(default=None, exclude=True)

    @model_validator(mode="after")
    def _ensure_prompt_from_messages(self) -> LLMRequest:
        if not self.prompt and self.messages:
            self.prompt = "\n\n".join(msg.content for msg in self.messages if msg.content)
        return self

    def resolved_messages(self) -> tuple[LLMMessage, ...]:
        """Return structured messages, falling back to a single user prompt."""
        if self.messages:
            return self.messages
        return (LLMMessage(role="user", content=self.prompt, cacheable=False),)


M = TypeVar("M", bound=BaseModel)


def salvage(model: type[M], data: object) -> M | None:
    """Validate ``data``; on failure drop each invalid leaf, then its list item (at most 3 passes), and retry.

    ``None`` when the root itself is unusable, so one bad item never fails a whole extraction.
    """
    data = copy.deepcopy(data)
    for step in range(4):
        try:
            return model.model_validate(data)
        except ValidationError as exc:
            errors = exc.errors()
        paths: set[tuple[str | int, ...]] = set()
        for error in errors:
            path = tuple(error["loc"])
            indexes = [n for n, part in enumerate(path) if isinstance(part, int)]
            paths.add(path[: indexes[-1] + 1] if indexes and (step or error["type"] == "missing") else path)
        if step == 3 or () in paths:
            return None
        for path in sorted(paths, key=lambda p: tuple(x if isinstance(x, int) else -1 for x in p), reverse=True):
            with suppress(KeyError, IndexError, TypeError):
                parent = data
                for part in path[:-1]:
                    parent = parent[part]  # type: ignore[index]
                del parent[path[-1]]  # type: ignore[attr-defined]
    return None


class LLMResult(BaseModel):
    """Validated structured output plus the model and usage that produced it."""

    request_id: RequestId
    parsed: BaseModel
    model_name: str
    usage: UsageSnapshot
    raw_text: str | None = None
    ttft_ns: int | None = None


class LLMPort(Protocol):
    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult: ...


class ToolSpec(BaseModel):
    """JSON-schema tool definition bound onto a model call."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    description: str
    parameters_schema: dict[str, object]


class ToolCallItem(BaseModel):
    """One model-emitted tool invocation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    name: str
    arguments: dict[str, object]


class LLMChatMessage(BaseModel):
    """One message turn in a tool-calling conversation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    role: Literal["system", "user", "assistant", "tool"]
    content: str
    tool_call_id: str | None = None
    tool_calls: tuple[ToolCallItem, ...] = ()


@dataclass(frozen=True)
class LLMToolRequest:
    """One tool-calling model turn."""

    prompt_id: str
    prompt_version: str
    messages: tuple[LLMChatMessage, ...]
    tools: tuple[ToolSpec, ...]
    model_role: ModelRole = "MODEL_FORM"
    priority: LLMPriority = LLMPriority.APPLICATION
    temperature: float | None = None
    max_tokens: int | None = None
    trace_meta: dict[str, int | str] = field(default_factory=dict)


@dataclass(frozen=True)
class LLMToolResponse:
    """Model response containing optional assistant text and zero or more tool calls."""

    content: str
    tool_calls: tuple[ToolCallItem, ...]
    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0


@runtime_checkable
class LLMToolPort(Protocol):
    def invoke_tools(self, request: LLMToolRequest) -> LLMToolResponse: ...


class LLMError(DomainError):
    """Base error for provider, timeout, schema, or context failures."""


class LLMTimeout(LLMError):
    """Inference exceeded its configured timeout."""


class LLMUnavailable(LLMError):
    """A transient provider failure (429, 5xx, no connection): wait and retry; no posting is at fault."""

    def __init__(self, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class SchemaFailure(StrEnum):
    """Closed diagnostic codes; response text and provider-supplied labels never enter the trace."""

    INVALID_ENVELOPE = "invalid_envelope"
    OUTPUT_LENGTH = "output_length"
    REFUSAL = "refusal"
    EMPTY_CONTENT = "empty_content"
    INVALID_JSON = "invalid_json"
    SCHEMA_MISMATCH = "schema_mismatch"


class LLMSchemaError(LLMError):
    """Model output failed structured schema validation."""

    def __init__(self, message: str, *, reason: SchemaFailure | None = None, section: str | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.completion_tokens: int | None = None
        self.section = section  # the résumé section whose extraction failed (``Experience``, ``full``), if any

    raw_text: str | None = None


class LLMCancelled(LLMError):
    """Inference request was cancelled."""


class LLMUnsupportedCapability(LLMError):
    """Configured model or role is unavailable or unsupported."""


class LLMContextOverflow(LLMError):
    """Input or prompt exceeded the model context window."""
