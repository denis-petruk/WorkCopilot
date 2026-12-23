"""What the app asks a model for, and how a call can fail."""

from __future__ import annotations

from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from job_automation.shared.errors import DomainError

ModelRole = Literal["MODEL_EXTRACT", "MODEL_WRITER"]


class LLMMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["system", "user", "assistant"]
    content: str


class LLMRequest(BaseModel):
    """One request for an answer of a given shape."""

    model_config = ConfigDict(extra="forbid")

    messages: tuple[LLMMessage, ...] = ()
    prompt_version: str = ""  # named in the trace
    model_role: ModelRole
    max_tokens: int = Field(gt=0)
    timeout_s: float = Field(gt=0)
    temperature: float = 0.0


class LLMResult(BaseModel):
    """The checked answer, and what it cost."""

    parsed: BaseModel
    model_name: str
    prompt_tokens: int = 0
    completion_tokens: int = 0


class LLMPort(Protocol):
    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult: ...


class LLMError(DomainError):
    """A model call failed."""


class LLMTimeout(LLMError):
    """No answer in time."""


class LLMUnavailable(LLMError):
    """A transient provider failure (429, 5xx, no connection): wait and retry; no posting is at fault."""


class LLMSchemaError(LLMError):
    """The answer does not have the asked-for shape. The message is a code, never text of the answer."""


class LLMUnsupportedCapability(LLMError):
    """The model or the key is missing."""


class LLMContextOverflow(LLMError):
    """The request is longer than the model reads."""
