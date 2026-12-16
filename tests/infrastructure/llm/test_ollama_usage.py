"""Ollama eval counts map to run-local usage; missing counts stay zero (S23-02, D9)."""

from __future__ import annotations

from types import SimpleNamespace

from job_automation.infrastructure.llm.ollama import _extract_usage


def test_ollama_response_maps_eval_counts_to_usage() -> None:  # S23-02
    raw = SimpleNamespace(
        response_metadata={"prompt_eval_count": 123, "eval_count": 45},
        usage_metadata={},
    )
    usage = _extract_usage(raw, elapsed_ms=10.0)
    assert usage.prompt_tokens == 123
    assert usage.completion_tokens == 45
    assert usage.calls == 1


def test_ollama_response_without_eval_counts_yields_zero_usage() -> None:  # S23-02
    raw = SimpleNamespace(response_metadata={}, usage_metadata=None)
    usage = _extract_usage(raw, elapsed_ms=10.0)
    assert usage.prompt_tokens == 0
    assert usage.completion_tokens == 0
    assert usage.calls == 1
