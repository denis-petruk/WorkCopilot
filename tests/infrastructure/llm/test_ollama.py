"""The Ollama adapter: error classification, usage, its runnable cache, and what a failed trace row may hold."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import httpx
import ollama
import pytest
from pydantic import BaseModel

from job_automation.infrastructure.llm.ollama import (
    OllamaLLMAdapter,
    _classify_ollama_response_error,
    _extract_usage,
)
from job_automation.infrastructure.llm.resume_parser import LLMResumeParser, ResumeExtraction
from job_automation.shared.ids import RequestId
from job_automation.shared.llm import (
    LLMContextOverflow,
    LLMError,
    LLMPriority,
    LLMRequest,
    LLMResult,
    LLMUnsupportedCapability,
    UsageSnapshot,
)
from job_automation.shared.llm_trace import TraceEvent, TracePublisher

_SENTINEL = "SYNTHETIC-EMAIL-SENTINEL-9731@example.invalid"
_SOURCE = "Test Example\nExperience\nDeveloper, Synthetic Studio, 2022-01 to 2024-01\n"


def _settings() -> SimpleNamespace:
    return SimpleNamespace(
        model_extract="synthetic-extract",
        llm_num_ctx=16_384,
        ollama_host="http://127.0.0.1:1",
        ollama_keep_alive="0s",
        ollama_num_predict=8192,
        ollama_temperature=0.0,
        ollama_reasoning=False,
        writer_temperature=0.0,
    )


def _complete_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "complete": True,
        "first_name": "Test",
        "middle_name": None,
        "last_name": "Example",
        "location_country": None,
        "professional_summary": None,
        "experience": [],
        "projects": [],
        "skills": [],
        "education": [],
        "credentials": [],
        "languages": [],
        "interests": [],
        "links": [],
    }
    payload.update(overrides)
    return payload


class _Runnable:
    def __init__(self, result: Any) -> None:
        self._result = result

    async def ainvoke(self, _payload: Any) -> Any:
        return self._result


class _FakePort:
    """Fake LLM port that returns a fixed result (or raises a fixed error) and records calls."""

    def __init__(self, *, result: LLMResult | None = None, error: Exception | None = None) -> None:
        self._result = result
        self._error = error
        self.calls: list[LLMRequest] = []

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        self.calls.append(request)
        if self._error is not None:
            raise self._error
        assert self._result is not None
        return self._result


def _failed_extraction(port: Any) -> tuple[LLMError, list[Any], list[TraceEvent]]:
    """Run the parser on a port that must fail; the error, the failed rows and every trace event."""
    events: list[TraceEvent] = []
    parser = LLMResumeParser(port, trace_publisher=TracePublisher(events.append), max_retries=0)
    with pytest.raises(LLMError) as caught:
        asyncio.run(parser.extract(_SOURCE))
    return caught.value, [event for event in events if event.event_type == "call.failed"], events


def _ollama(runnable: Any) -> OllamaLLMAdapter:
    return OllamaLLMAdapter(_settings(), "MODEL_EXTRACT", runnable_factory=lambda _name, _schema, _request: runnable)


def _assert_unchained(error: LLMError) -> None:
    """``error`` hides the adapter's own error, and that one carries no vendor exception."""
    adapter_error = error.__context__
    assert adapter_error is not None
    assert adapter_error.__cause__ is None
    assert adapter_error.__context__ is None


def test_schema_failure_reports_loc_type_without_values() -> None:
    wrong_type = _complete_payload(first_name={"email": _SENTINEL})
    error, failed, events = _failed_extraction(_ollama(_Runnable({"parsed": wrong_type, "raw": None})))
    assert _SENTINEL not in str(error)
    _assert_unchained(error)
    assert all(_SENTINEL not in event.model_dump_json() for event in events)
    assert len(failed) == 1
    assert failed[0].error.code == "schema_validation"
    assert failed[0].validation_loc is not None and "first_name" in failed[0].validation_loc
    assert failed[0].validation_type


class _RaisingRunnable:
    async def ainvoke(self, _payload: Any) -> Any:
        raise httpx.ConnectError("synthetic connection refused")


def test_transport_failure_has_no_cause_or_context() -> None:
    error, _, _ = _failed_extraction(_ollama(_RaisingRunnable()))
    _assert_unchained(error)


def test_failed_row_records_partial_token_counts() -> None:
    port = _FakePort(
        result=LLMResult(
            request_id=RequestId("synthetic-request"),
            parsed=ResumeExtraction.model_validate(_complete_payload()),
            model_name="synthetic-extract",
            usage=UsageSnapshot(calls=1, prompt_tokens=5000, completion_tokens=8192),
        )
    )
    _, failed, _ = _failed_extraction(port)
    assert len(failed) == 1
    assert failed[0].error.code == "resume:output_limit_reached"
    assert failed[0].metrics is not None
    assert (failed[0].metrics.prompt_eval_count, failed[0].metrics.eval_count) == (5000, 8192)


def test_failed_row_without_usage_is_null() -> None:
    _, failed, _ = _failed_extraction(_FakePort(error=LLMError("synthetic transport failure without usage")))
    assert len(failed) == 1
    assert failed[0].metrics is not None
    assert (failed[0].metrics.prompt_eval_count, failed[0].metrics.eval_count) == (None, None)


def _same_named_schemas() -> tuple[type[BaseModel], type[BaseModel]]:
    class Extraction(BaseModel):
        title: str

    first = Extraction

    class Extraction(BaseModel):  # type: ignore[no-redef]  # same __name__, different fields
        company: str

    return first, Extraction


def test_runnable_cache_is_keyed_by_schema_class_not_name() -> None:  # FLS-03
    first, second = _same_named_schemas()
    assert first.__name__ == second.__name__ and first is not second
    adapter = OllamaLLMAdapter(_settings(), "MODEL_EXTRACT")
    request = LLMRequest(
        request_id=RequestId("synthetic-request"),
        prompt="synthetic",
        schema_name="Extraction",
        model_role="MODEL_EXTRACT",
        priority=LLMPriority.APPLICATION,
        max_tokens=64,
        timeout_s=5.0,
    )

    first_runnable = adapter._build_runnable("synthetic-extract", first, request)
    second_runnable = adapter._build_runnable("synthetic-extract", second, request)

    assert first_runnable is not second_runnable
    assert adapter._build_runnable("synthetic-extract", first, request) is first_runnable
    assert adapter._build_runnable("synthetic-extract", second, request) is second_runnable


@pytest.mark.parametrize(
    ("body", "status", "kind", "message"),
    [
        ("model not found", 404, LLMUnsupportedCapability, "MODEL_FORM model is unavailable in Ollama"),
        ("context length exceeded", 400, LLMContextOverflow, "local Ollama request exceeded context window"),
        ("invalid model name", 400, LLMError, "invalid model name"),
        ("first line\n" + "x" * 1000, 500, LLMError, "local Ollama returned error status 500: first line x"),
    ],
)
def test_response_errors_keep_a_short_one_line_detail(
    body: str, status: int, kind: type[LLMError], message: str
) -> None:  # FIX-R2-04
    error = _classify_ollama_response_error(ollama.ResponseError(body, status), "MODEL_FORM")
    assert isinstance(error, kind) and message in str(error)
    assert "\n" not in str(error) and len(str(error)) <= 210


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
