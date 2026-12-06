"""Offline characterization tests for LLMResumeParser using a typed fake LLMPort."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import pytest
from pydantic import BaseModel

from job_automation.infrastructure.llm.resume_parser import LLMResumeParser, ResumeExtraction
from job_automation.shared.llm import LLMRequest, LLMResult, LLMSchemaError, LLMTimeout, UsageSnapshot


class _WrongPayload(BaseModel):
    marker: str = "unexpected"


class _FakeLLMPort:
    def __init__(self, handler: Callable[[LLMRequest, type[BaseModel]], BaseModel]) -> None:
        self._handler = handler
        self.calls: list[tuple[LLMRequest, type[BaseModel]]] = []

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        self.calls.append((request, schema))
        parsed = self._handler(request, schema)
        return LLMResult(
            request_id=request.request_id,
            parsed=parsed,
            model_name="synthetic-extract",
            usage=UsageSnapshot(),
        )


def test_parse_maps_fake_extraction() -> None:
    port = _FakeLLMPort(lambda _req, _schema: ResumeExtraction(first_name="Test", last_name="Example"))
    parser = LLMResumeParser(port)

    candidate = asyncio.run(parser.parse("Test Example\nSynthetic line without labeled sections."))

    assert candidate.first_name == "Test"
    assert candidate.last_name == "Example"
    assert len(port.calls) == 1
    assert port.calls[0][1] is ResumeExtraction


def test_parse_rejects_empty_input_before_port() -> None:
    port = _FakeLLMPort(lambda _req, _schema: ResumeExtraction(first_name="Test", last_name="Example"))
    parser = LLMResumeParser(port)

    with pytest.raises(ValueError, match="empty"):
        asyncio.run(parser.parse("   \n\t  "))

    assert port.calls == []


def test_parse_redacts_sensitive_fixture_before_port() -> None:
    marker = "SYNTHETIC-PRIVATE-MARKER-000"
    neutral_line = "Summary: Synthetic neutral summary line."
    fixture_text = f"Test Example\nSecurity Clearance\n{marker}\n{neutral_line}\n"
    port = _FakeLLMPort(lambda _req, _schema: ResumeExtraction(first_name="Test", last_name="Example"))
    parser = LLMResumeParser(port)

    candidate = asyncio.run(parser.parse(fixture_text))

    assert candidate.first_name == "Test"
    assert len(port.calls) == 1
    sent_request = port.calls[0][0]
    all_contents = [msg.content for msg in sent_request.resolved_messages()]
    assert sent_request.prompt
    assert marker not in sent_request.prompt
    assert all(marker not in content for content in all_contents)
    assert any(neutral_line in content for content in all_contents)
    assert any("[REDACTED_HARD_PII]" in content for content in all_contents)


def test_parse_rejects_wrong_response_schema() -> None:
    port = _FakeLLMPort(lambda _req, _schema: _WrongPayload())
    parser = LLMResumeParser(port)

    with pytest.raises(LLMSchemaError):
        asyncio.run(parser.parse("Test Example\nSynthetic line without labeled sections."))

    assert len(port.calls) == 1


def test_parse_propagates_typed_timeout() -> None:
    def _raise_timeout(_req: LLMRequest, _schema: type[BaseModel]) -> BaseModel:
        raise LLMTimeout("synthetic_timeout")

    port = _FakeLLMPort(_raise_timeout)
    parser = LLMResumeParser(port)

    with pytest.raises(LLMTimeout, match="synthetic_timeout"):
        asyncio.run(parser.parse("Test Example\nSynthetic line without labeled sections."))

    assert len(port.calls) == 1
