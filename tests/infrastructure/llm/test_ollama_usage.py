"""Ollama eval counts map to run-local usage; missing counts stay zero (S23-02, D9)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from job_automation.infrastructure.llm.ollama import _extract_usage


@pytest.mark.parametrize(
    ("metadata", "usage_metadata", "prompt", "completion"),
    [({"prompt_eval_count": 123, "eval_count": 45}, {}, 123, 45), ({}, None, 0, 0)],
)
def test_ollama_eval_counts_map_to_usage(
    metadata: dict[str, int], usage_metadata: dict[str, int] | None, prompt: int, completion: int
) -> None:  # S23-02
    raw = SimpleNamespace(response_metadata=metadata, usage_metadata=usage_metadata)
    usage = _extract_usage(raw, elapsed_ms=10.0)
    assert (usage.prompt_tokens, usage.completion_tokens, usage.calls) == (prompt, completion, 1)
