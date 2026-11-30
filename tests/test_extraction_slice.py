"""Phase 13: Ollama adapter token accounting from provider metadata, never persisted."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from pydantic import BaseModel

from application.ports import UsageSnapshot
from domain.candidate import CandidateInterestInference
from infrastructure.ollama_client import OllamaLLMClient


class _Raw:
    def __init__(self, metadata: dict[str, Any] | None = None, usage: dict[str, Any] | None = None) -> None:
        self.response_metadata = metadata or {}
        self.usage_metadata = usage


class _Runnable:
    def __init__(self, payloads: list[Any]) -> None:
        self.payloads = list(payloads)

    async def ainvoke(self, prompt: str) -> Any:
        item = self.payloads.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _client(monkeypatch: pytest.MonkeyPatch, runnable: _Runnable) -> OllamaLLMClient:
    monkeypatch.setenv("MODEL_EXTRACT", "fake-model")
    client = object.__new__(OllamaLLMClient)
    client._usage = UsageSnapshot()  # type: ignore[attr-defined]
    client._runnables = {}  # type: ignore[attr-defined]
    client._call_lock = asyncio.Lock()  # type: ignore[attr-defined]
    client._get_runnable = lambda *args: runnable  # type: ignore[attr-defined]
    return client


def _payload(model: CandidateInterestInference, raw: _Raw) -> dict[str, Any]:
    return {"parsed": model, "raw": raw, "parsing_error": None}


def test_provider_metadata_is_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    model = CandidateInterestInference(candidate_interests=["SQL"])
    client = _client(monkeypatch, _Runnable([_payload(model, _Raw({"prompt_eval_count": 12, "eval_count": 7}))]))
    result = asyncio.run(client.invoke("prompt", CandidateInterestInference))
    assert result == model
    assert client.usage_snapshot() == UsageSnapshot(calls=1, prompt_tokens=12, completion_tokens=7)


def test_absent_metadata_counts_call_with_zero_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(
        monkeypatch, _Runnable([_payload(CandidateInterestInference(), _Raw())])
    )
    asyncio.run(client.invoke("prompt", CandidateInterestInference))
    assert client.usage_snapshot() == UsageSnapshot(calls=1, prompt_tokens=0, completion_tokens=0)


def test_usage_metadata_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(
        monkeypatch,
        _Runnable([_payload(CandidateInterestInference(), _Raw(usage={"input_tokens": 5, "output_tokens": 3}))]),
    )
    asyncio.run(client.invoke("prompt", CandidateInterestInference))
    assert client.usage_snapshot() == UsageSnapshot(calls=1, prompt_tokens=5, completion_tokens=3)


def test_reset_usage_clears_all_counters(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(
        monkeypatch, _Runnable([_payload(CandidateInterestInference(), _Raw({"prompt_eval_count": 1}))])
    )
    asyncio.run(client.invoke("prompt", CandidateInterestInference))
    client.reset_usage()
    assert client.usage_snapshot() == UsageSnapshot()


def test_failed_call_is_not_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    failing = {"parsed": None, "raw": _Raw(), "parsing_error": "bad schema"}
    client = _client(monkeypatch, _Runnable([failing, failing]))
    with pytest.raises(ValueError):
        asyncio.run(client.invoke("prompt", CandidateInterestInference))
    assert client.usage_snapshot() == UsageSnapshot()


class _Uncapped(BaseModel):
    value: int = 0


def test_num_predict_ceiling_is_forwarded(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[Any, ...]] = []
    payload = {"parsed": _Uncapped(value=1), "raw": _Raw(), "parsing_error": None}
    monkeypatch.setenv("MODEL_EXTRACT", "fake-model")
    client = object.__new__(OllamaLLMClient)
    client._usage = UsageSnapshot()  # type: ignore[attr-defined]
    client._runnables = {}  # type: ignore[attr-defined]
    client._call_lock = asyncio.Lock()  # type: ignore[attr-defined]
    client._get_runnable = lambda *args: (seen.append(args), _Runnable([payload]))[1]  # type: ignore[attr-defined]
    asyncio.run(client.invoke("prompt", _Uncapped, num_predict=1024))
    assert seen[0][2] == 1024
