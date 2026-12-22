"""Prompt budget calibration (S37-01): a 3.5 chars-per-token estimate and fail-closed output budgets."""

from __future__ import annotations

import pytest

from job_automation.infrastructure.llm.budget import output_budget, prompt_token_estimate
from job_automation.shared.llm import LLMContextOverflow, LLMMessage

_CV_TEXT = ("Built synthetic résumé index tooling for offline tests; documented intake evidence. " * 200)[:16_000]


def _budget(content: str, context_limit: int) -> int:
    messages = (LLMMessage(role="user", content=content),)
    return output_budget(
        messages, max_tokens=8192, context_limit=context_limit, overhead_tokens=512, minimum_tokens=512, code="resume"
    )


@pytest.mark.parametrize(
    ("content", "context_limit", "expected"),
    [
        (_CV_TEXT, 16_384, 8192),  # a 16k-character prompt keeps the whole output budget
        # 30,000 chars estimate to 8,573 prompt tokens; 12,000 - 8,573 - 512 leaves 2,915 for output.
        ("x" * 30_000, 12_000, 2_915),
    ],
)
def test_output_budget(content: str, context_limit: int, expected: int) -> None:
    assert len(_CV_TEXT) == 16_000
    assert _budget(content, context_limit) == expected


def test_estimate_within_1_35x_of_realistic_range() -> None:
    assert prompt_token_estimate((LLMMessage(role="user", content=_CV_TEXT),)) <= 1.35 * (16_000 / 4.0)


def test_output_budget_fails_closed_below_minimum() -> None:
    with pytest.raises(LLMContextOverflow, match="context_budget_insufficient"):
        _budget("x" * 60_000, 16_384)
