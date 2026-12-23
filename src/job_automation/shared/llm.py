"""Shared LLM contracts consumed by extraction and implemented by the model adapter."""

from __future__ import annotations

from enum import IntEnum, StrEnum
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from job_automation.shared.errors import DomainError
from job_automation.shared.ids import RequestId

ModelRole = Literal["MODEL_EXTRACT", "MODEL_WRITER"]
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
    """Token use of one model call."""

    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0


class LLMRequest(BaseModel):
    """One structured-output request."""

    model_config = ConfigDict(extra="forbid")

    request_id: RequestId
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
    trace_meta: dict[str, int] = Field(default_factory=dict)  # int-only counts forwarded to traces; no PII


class LLMResult(BaseModel):
    """Validated structured output plus the model and usage that produced it."""

    request_id: RequestId
    parsed: BaseModel
    model_name: str
    usage: UsageSnapshot
    raw_text: str | None = None


class LLMPort(Protocol):
    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult: ...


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


class LLMUnsupportedCapability(LLMError):
    """Configured model or role is unavailable or unsupported."""


class LLMContextOverflow(LLMError):
    """Input or prompt exceeded the model context window."""
