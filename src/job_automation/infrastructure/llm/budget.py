"""Shared character-based prompt and output token budget estimator."""

from __future__ import annotations

import math
from collections.abc import Sequence

from job_automation.shared.llm import LLMContextOverflow, LLMMessage

CHARS_PER_TOKEN: float = 3.5


def prompt_token_estimate(messages: Sequence[LLMMessage]) -> int:
    """Estimate prompt tokens at 3.5 characters per token, plus one per message (S37-01)."""
    return sum(math.ceil(len(message.content) / CHARS_PER_TOKEN) + 1 for message in messages)


def output_budget(
    messages: Sequence[LLMMessage],
    *,
    max_tokens: int,
    context_limit: int,
    overhead_tokens: int,
    minimum_tokens: int,
    code: str,
) -> int:
    """Compute bounded output token budget or fail closed on context overflow."""
    budget = min(max_tokens, context_limit - (prompt_token_estimate(messages) + overhead_tokens))
    if budget < min(max_tokens, minimum_tokens):
        raise LLMContextOverflow(f"{code}:context_budget_insufficient")
    return budget


__all__ = ["output_budget", "prompt_token_estimate"]
