"""Failure details for the Ollama adapter and resume trace rows (S37-02): codes, counts and locations only."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import httpx
from pydantic import BaseModel

from job_automation.infrastructure.llm.ollama import OllamaLLMAdapter
from job_automation.infrastructure.llm.resume_parser import LLMResumeParser, ResumeExtraction
from job_automation.shared.ids import RequestId
from job_automation.shared.llm import LLMError, LLMPriority, LLMRequest, LLMResult, UsageSnapshot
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


def _failed_events(events: list[TraceEvent]) -> list[Any]:
    return [event for event in events if event.event_type == "call.failed"]


def test_schema_failure_reports_loc_type_without_values() -> None:
    wrong_type = _complete_payload(first_name={"email": _SENTINEL})
    adapter = OllamaLLMAdapter(
        _settings(),
        "MODEL_EXTRACT",
        runnable_factory=lambda _name, _schema, _request: _Runnable({"parsed": wrong_type, "raw": None}),
    )
    events: list[TraceEvent] = []
    parser = LLMResumeParser(adapter, trace_publisher=TracePublisher(events.append), max_retries=0)

    try:
        asyncio.run(parser.extract(_SOURCE))
    except Exception as exc:  # the parser's typed failure is the subject under test
        assert _SENTINEL not in str(exc)
        adapter_error = exc.__context__  # the OllamaSchemaError the adapter raised
        assert adapter_error is not None
        assert adapter_error.__cause__ is None
        assert adapter_error.__context__ is None
    else:
        raise AssertionError("schema failure must raise")

    assert all(_SENTINEL not in event.model_dump_json() for event in events)
    failed = _failed_events(events)
    assert len(failed) == 1
    assert failed[0].error.code == "schema_validation"
    assert failed[0].validation_loc is not None and "first_name" in failed[0].validation_loc
    assert failed[0].validation_type


class _RaisingRunnable:
    async def ainvoke(self, _payload: Any) -> Any:
        raise httpx.ConnectError("synthetic connection refused")


def test_transport_failure_has_no_cause_or_context() -> None:
    adapter = OllamaLLMAdapter(
        _settings(),
        "MODEL_EXTRACT",
        runnable_factory=lambda _name, _schema, _request: _RaisingRunnable(),
    )
    parser = LLMResumeParser(adapter, max_retries=0)
    try:
        asyncio.run(parser.extract(_SOURCE))
    except LLMError as exc:
        adapter_error = exc.__context__  # the OllamaCallError the adapter raised
        assert adapter_error is not None
        assert adapter_error.__cause__ is None
        assert adapter_error.__context__ is None
    else:
        raise AssertionError("transport failure must raise")


def test_failed_row_records_partial_token_counts() -> None:
    port = _FakePort(
        result=LLMResult(
            request_id=RequestId("synthetic-request"),
            parsed=ResumeExtraction.model_validate(_complete_payload()),
            model_name="synthetic-extract",
            usage=UsageSnapshot(calls=1, prompt_tokens=5000, completion_tokens=8192),
        )
    )
    events: list[TraceEvent] = []
    parser = LLMResumeParser(port, trace_publisher=TracePublisher(events.append), max_retries=0)

    try:
        asyncio.run(parser.extract(_SOURCE))
    except LLMError:
        pass
    else:
        raise AssertionError("length truncation must raise")

    failed = _failed_events(events)
    assert len(failed) == 1
    assert failed[0].error.code == "resume:output_limit_reached"
    assert failed[0].metrics is not None
    assert failed[0].metrics.prompt_eval_count == 5000
    assert failed[0].metrics.eval_count == 8192


def test_failed_row_without_usage_is_null() -> None:
    port = _FakePort(error=LLMError("synthetic transport failure without usage"))
    events: list[TraceEvent] = []
    parser = LLMResumeParser(port, trace_publisher=TracePublisher(events.append), max_retries=0)

    try:
        asyncio.run(parser.extract(_SOURCE))
    except LLMError:
        pass
    else:
        raise AssertionError("transport failure must raise")

    failed = _failed_events(events)
    assert len(failed) == 1
    assert failed[0].metrics is not None
    assert failed[0].metrics.prompt_eval_count is None
    assert failed[0].metrics.eval_count is None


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
