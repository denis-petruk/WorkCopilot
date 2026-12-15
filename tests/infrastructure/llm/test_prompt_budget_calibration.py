"""Prompt budget calibration (S37-01): a 3.5 chars-per-token estimate and fail-closed output budgets."""

from __future__ import annotations

import pytest

from job_automation.infrastructure.llm.budget import output_budget, prompt_token_estimate
from job_automation.shared.llm import LLMContextOverflow, LLMMessage

_CV_TEXT = ("Built synthetic résumé index tooling for offline tests; documented intake evidence. " * 200)[:16_000]


def test_default_budget_keeps_8192_output_for_16k_char_prompt() -> None:
    messages = (LLMMessage(role="user", content=_CV_TEXT),)
    assert len(_CV_TEXT) == 16_000
    budget = output_budget(
        messages,
        max_tokens=8192,
        context_limit=16_384,
        overhead_tokens=512,
        minimum_tokens=512,
        code="resume",
    )
    assert budget == 8192


def test_estimate_within_1_35x_of_realistic_range() -> None:
    messages = (LLMMessage(role="user", content=_CV_TEXT),)
    estimate = prompt_token_estimate(messages)
    assert estimate <= 1.35 * (16_000 / 4.0)


def test_output_budget_clamps_near_context_limit() -> None:
    # 30,000 chars estimate to 8,573 prompt tokens; 12,000 - 8,573 - 512 leaves 2,915 for output.
    messages = (LLMMessage(role="user", content="x" * 30_000),)
    budget = output_budget(
        messages,
        max_tokens=8192,
        context_limit=12_000,
        overhead_tokens=512,
        minimum_tokens=512,
        code="resume",
    )
    assert budget == 2_915


def test_output_budget_fails_closed_below_minimum() -> None:
    messages = (LLMMessage(role="user", content="x" * 60_000),)
    with pytest.raises(LLMContextOverflow, match="context_budget_insufficient"):
        output_budget(
            messages,
            max_tokens=8192,
            context_limit=16_384,
            overhead_tokens=512,
            minimum_tokens=512,
            code="resume",
        )
