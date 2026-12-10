"""Shared LLM contracts consumed by extraction and implemented by Ollama."""

from __future__ import annotations

from enum import IntEnum
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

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

    @property
    def cache_hit_ratio(self) -> float:
        if self.prompt_tokens <= 0:
            return 0.0
        return min(1.0, max(0.0, self.cached_prompt_tokens / self.prompt_tokens))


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
    stream_ttft: bool = False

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


class LLMError(DomainError):
    """Base error for provider, timeout, schema, or context failures."""


class LLMTimeout(LLMError):
    """Inference exceeded its configured timeout."""


class LLMSchemaError(LLMError):
    """Model output failed structured schema validation."""

    raw_text: str | None = None


class LLMCancelled(LLMError):
    """Inference request was cancelled."""


class LLMUnsupportedCapability(LLMError):
    """Configured model or role is unavailable or unsupported."""


class LLMContextOverflow(LLMError):
    """Input or prompt exceeded the model context window."""
