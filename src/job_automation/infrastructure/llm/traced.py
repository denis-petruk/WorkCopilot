"""The failure handling of one résumé extraction call."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from typing import Final, TypeVar

from pydantic import BaseModel, ValidationError

from job_automation.shared.llm import (
    LLMContextOverflow,
    LLMError,
    LLMPort,
    LLMRequest,
    LLMResult,
    LLMSchemaError,
    LLMTimeout,
    LLMUnsupportedCapability,
)

_T = TypeVar("_T")
# Codes a caller may raise itself; they win over the generic mapping.
_SPECIFIC: Final = frozenset({"output_limit_reached", "token_usage_missing", "invalid_structure"})


def _failure_code(exc: Exception, prefix: str) -> str:
    head, _, rest = str(exc).partition(":")
    if head == prefix and rest in _SPECIFIC:
        return str(exc)
    if isinstance(exc, LLMTimeout):
        return "timeout"
    if isinstance(exc, (LLMSchemaError, ValidationError)):
        return "schema_validation"
    return "transport"


async def observed_call(
    llm: LLMPort,
    request: LLMRequest,
    schema: type[BaseModel],
    *,
    prefix: str,
    accept: Callable[[LLMResult], _T],
    recover: Callable[[LLMError | ValidationError, str, Mapping[str, int]], _T | None],
    limit_s: float,
) -> _T | None:
    """``accept`` of the model's answer. A failed answer goes to ``recover``, which returns a replacement, raises,
    or returns None to ask for another try. Errors leave with a ``prefix:`` code and no model output."""
    result: LLMResult | None = None
    try:
        async with asyncio.timeout(limit_s):
            result = await llm.invoke(request, schema)
        return accept(result)
    except TimeoutError:
        raise LLMTimeout(f"{prefix}:timeout") from None
    except (LLMContextOverflow, LLMUnsupportedCapability) as exc:
        code = "context_limit" if isinstance(exc, LLMContextOverflow) else "model_unavailable"
        raise type(exc)(f"{prefix}:{code}") from None
    except (LLMError, ValidationError) as exc:
        counts = {} if result is None else {"eval_count": result.usage.completion_tokens}
        return recover(exc, _failure_code(exc, prefix), counts)
