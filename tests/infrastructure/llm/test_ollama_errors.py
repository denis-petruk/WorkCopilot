"""Ollama response-error classification keeps a sanitized detail (FIX-R2-04, D6)."""

from __future__ import annotations

import ollama
import pytest

from job_automation.infrastructure.llm.ollama import _classify_ollama_response_error
from job_automation.shared.llm import LLMContextOverflow, LLMError, LLMUnsupportedCapability


def test_400_surfaces_invalid_model_name() -> None:  # FIX-R2-04
    error = _classify_ollama_response_error(ollama.ResponseError("invalid model name", 400), "MODEL_FORM")
    assert isinstance(error, LLMError)
    assert "invalid model name" in str(error) and "status 400" in str(error)


def test_error_detail_single_line_capped() -> None:  # FIX-R2-04
    body = "first line\n" + ("x" * 1000)
    error = _classify_ollama_response_error(ollama.ResponseError(body, 500), "MODEL_FORM")
    message = str(error)
    assert "\n" not in message and "\r" not in message
    prefix = "local Ollama returned error status 500: "
    assert message.startswith(prefix)
    assert 0 < len(message) - len(prefix) <= 160


@pytest.mark.parametrize(
    ("body", "status", "kind", "message"),
    [
        ("model not found", 404, LLMUnsupportedCapability, "MODEL_FORM model is unavailable in Ollama"),
        ("context length exceeded", 400, LLMContextOverflow, "local Ollama request exceeded context window"),
    ],
)
def test_404_and_overflow_unchanged(body: str, status: int, kind: type[LLMError], message: str) -> None:  # FIX-R2-04
    error = _classify_ollama_response_error(ollama.ResponseError(body, status), "MODEL_FORM")
    assert type(error) is kind
    assert str(error) == message
