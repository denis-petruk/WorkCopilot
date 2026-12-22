"""One traced model call and the failure handling every extraction adapter shares."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from time import perf_counter_ns
from typing import Any, Final, TypeVar, get_args

from pydantic import BaseModel, ValidationError

from job_automation.shared.llm import (
    LLMCancelled,
    LLMContextOverflow,
    LLMError,
    LLMPort,
    LLMRequest,
    LLMResult,
    LLMSchemaError,
    LLMTimeout,
    LLMUnsupportedCapability,
)
from job_automation.shared.llm_trace import ErrorCode, InferenceAttempt, TracePublisher, observe_inference

_T = TypeVar("_T")
_SPECIFIC_CODES: Final[dict[str, ErrorCode]] = {
    code: code for code in get_args(ErrorCode) if code.startswith("resume:")
}


def _failure_code(exc: Exception, prefix: str) -> ErrorCode:
    """A specific code listed in ``ErrorCode`` for this caller wins over the generic mapping (S37-02, D5)."""
    message = str(exc)
    if message.startswith(f"{prefix}:") and (specific := _SPECIFIC_CODES.get(message)) is not None:
        return specific
    if isinstance(exc, LLMTimeout):
        return "timeout"
    if isinstance(exc, (LLMSchemaError, ValidationError)):
        return "schema_validation"
    return "transport"


def reported_counts(exc: Exception, result: LLMResult | None) -> Mapping[str, int]:
    """Token counts for a failed row: the completed response's usage when one arrived, else what the error carried."""
    if result is not None:
        return {"prompt_eval_count": result.usage.prompt_tokens, "eval_count": result.usage.completion_tokens}
    usage = getattr(exc, "partial_usage", None)
    return usage if isinstance(usage, Mapping) else {}


class _Row:
    """The trace row of one call; does nothing when tracing is off."""

    def __init__(self, attempt: InferenceAttempt | None, request: LLMRequest, model_name: str, version: str) -> None:
        self.attempt = attempt
        self.started = perf_counter_ns()
        if attempt:
            attempt.start(
                request.schema_name,
                request.model_role,
                model_name,
                prompt_version=version,
                num_ctx=request.context_limit,
                num_predict=request.max_tokens,
            )

    def fail(self, code: ErrorCode, exc: Exception | None = None, counts: Mapping[str, int] | None = None) -> None:
        """``exc`` and ``counts`` are given when the caller reports usage and validation detail."""
        if not self.attempt:
            return
        details: dict[str, Any] = {}
        if exc is not None and counts is not None:
            details = {
                "prompt_eval_count": counts.get("prompt_eval_count"),
                "eval_count": counts.get("eval_count"),
                "validation_loc": tuple(getattr(exc, "validation_loc", ())),
                "validation_type": tuple(getattr(exc, "validation_type", ())),
            }
        self.attempt.fail(code, elapsed_ns=perf_counter_ns() - self.started, **details)

    def complete(self, result: LLMResult) -> None:
        if self.attempt:
            self.attempt.complete(
                result.model_name,
                {
                    "prompt_eval_count": result.usage.prompt_tokens,
                    "eval_count": result.usage.completion_tokens,
                    "client_elapsed_ns": perf_counter_ns() - self.started,
                },
            )


async def observed_call(
    llm: LLMPort,
    request: LLMRequest,
    schema: type[BaseModel],
    *,
    publisher: TracePublisher | None,
    model_name: str,
    version: str,
    prefix: str,
    accept: Callable[[LLMResult], _T],
    recover: Callable[[LLMError | ValidationError, ErrorCode, Mapping[str, int]], _T | None],
    limit_s: float | None = None,
    report_usage: bool = False,
) -> _T | None:
    """``accept`` of the model's answer. A failed answer goes to ``recover``, which returns a replacement, raises,
    or returns None to ask for another try. Errors leave with a ``prefix:`` code and no model output."""
    with observe_inference(publisher) as attempt:
        row = _Row(attempt, request, model_name, version)
        result: LLMResult | None = None
        try:
            async with asyncio.timeout(limit_s):
                result = await llm.invoke(request, schema)
            accepted = accept(result)
        except TimeoutError:
            if limit_s is None:
                raise
            row.fail("timeout")
            raise LLMTimeout(f"{prefix}:timeout") from None
        except (asyncio.CancelledError, LLMCancelled) as exc:
            row.fail("cancelled")
            if isinstance(exc, LLMCancelled):
                raise LLMCancelled(f"{prefix}:cancelled") from None
            raise asyncio.CancelledError() from None
        except (LLMContextOverflow, LLMUnsupportedCapability) as exc:
            code: ErrorCode = "context_limit" if isinstance(exc, LLMContextOverflow) else "model_unavailable"
            row.fail(code, exc, reported_counts(exc, result) if report_usage else None)
            raise type(exc)(f"{prefix}:{code}") from None
        except (LLMError, ValidationError) as exc:
            failure = _failure_code(exc, prefix)
            counts = reported_counts(exc, result)
            row.fail(failure, exc, counts if report_usage else None)
            return recover(exc, failure, counts)
        row.complete(result)
        return accepted
