"""Phase 6-7: usage-aware LLM port and the read-only résumé library port."""

from __future__ import annotations

import inspect
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest
from pydantic import BaseModel

from application.ports import LLMClient, ResumeLibrary, UsageSnapshot
from domain.tailoring import ResumeSummary


class _ConformingLLM:
    def __init__(self) -> None:
        self.reset_calls = 0

    def model_name(self, model_env: str = "MODEL_EXTRACT") -> str:
        return f"fake-{model_env}"

    async def invoke(
        self,
        prompt: str,
        schema: type[BaseModel],
        *,
        model_env: str = "MODEL_EXTRACT",
        num_predict: int | None = None,
    ) -> BaseModel:
        raise NotImplementedError

    def check_health(self, required_models: tuple[str, ...] = ()) -> tuple[bool, str]:
        return True, "ok"

    def usage_snapshot(self) -> UsageSnapshot:
        return UsageSnapshot()

    def reset_usage(self) -> None:
        self.reset_calls += 1


class _StubLibrary:
    def list_available(self) -> tuple[ResumeSummary, ...]:
        return ()

    def resolve(self, resume_id: str) -> Path | None:
        return None


def test_usage_snapshot_defaults_and_frozen() -> None:
    snapshot = UsageSnapshot()
    assert (snapshot.calls, snapshot.prompt_tokens, snapshot.completion_tokens) == (0, 0, 0)
    with pytest.raises(FrozenInstanceError):
        snapshot.calls = 1  # type: ignore[misc]


def test_llm_invoke_is_keyword_only_after_prompt() -> None:
    parameters = inspect.signature(_ConformingLLM.invoke).parameters
    assert parameters["num_predict"].kind is inspect.Parameter.KEYWORD_ONLY
    assert parameters["model_env"].kind is inspect.Parameter.KEYWORD_ONLY
    with pytest.raises(TypeError):
        _ConformingLLM().invoke("prompt", BaseModel, "MODEL_WRITER")  # type: ignore[call-arg]


def test_fake_llm_conforms_to_protocol() -> None:
    fake: LLMClient = _ConformingLLM()
    assert fake.usage_snapshot() == UsageSnapshot()
    assert fake.check_health() == (True, "ok")


def test_reset_usage_is_idempotent_for_fakes() -> None:
    fake = _ConformingLLM()
    fake.reset_usage()
    fake.reset_usage()
    assert fake.reset_calls == 2


def test_resume_library_stub_satisfies_protocol() -> None:
    library: ResumeLibrary = _StubLibrary()
    assert library.list_available() == ()
    assert library.resolve("0123456789abcdef") is None
