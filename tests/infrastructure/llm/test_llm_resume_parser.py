"""Offline extraction boundary tests using a typed fake LLM port."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Sequence

import pytest
from pydantic import BaseModel, ValidationError

from job_automation.candidate.domain.intake import ExtractedResume
from job_automation.infrastructure.llm.budget import prompt_token_estimate
from job_automation.infrastructure.llm.resume_parser import LLMResumeParser, ResumeExtraction
from job_automation.infrastructure.llm.skill_relation_proposer import LLMSkillRelationProposer
from job_automation.shared.errors import EmptyDocumentError
from job_automation.shared.llm import (
    LLMCancelled,
    LLMContextOverflow,
    LLMRequest,
    LLMResult,
    LLMSchemaError,
    LLMTimeout,
    UsageSnapshot,
)
from job_automation.shared.llm_trace import TraceEvent, TracePayloadSink, TracePublisher

_SOURCE = "Test Example\nExperience\nDeveloper, Synthetic Studio, 2022-01 to 2024-01\n"


def _complete_response() -> dict[str, object]:
    return {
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


class _WrongPayload(BaseModel):
    marker: str = "unexpected"


class _FakeLLMPort:
    def __init__(
        self,
        handler: Callable[[LLMRequest, type[BaseModel]], BaseModel] | None = None,
        *,
        usage: Callable[[LLMRequest], UsageSnapshot] | None = None,
    ) -> None:
        self._handler = handler
        self._usage = usage
        self.calls: list[tuple[LLMRequest, type[BaseModel]]] = []

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        self.calls.append((request, schema))
        parsed = self._handler(request, schema) if self._handler else schema.model_validate(_complete_response())
        usage = self._usage(request) if self._usage else UsageSnapshot(calls=1, prompt_tokens=700, completion_tokens=85)
        return LLMResult(
            request_id=request.request_id,
            parsed=parsed,
            model_name="synthetic-extract",
            usage=usage,
        )


def test_extract_returns_dto_in_one_call() -> None:
    port = _FakeLLMPort()
    result = asyncio.run(LLMResumeParser(port).extract(_SOURCE))

    assert type(result) is ExtractedResume
    assert (result.first_name, result.last_name) == ("Test", "Example")
    assert len(port.calls) == 1
    assert port.calls[0][1] is ResumeExtraction


def test_extract_sends_marked_few_shot_then_the_bounded_resume() -> None:
    port = _FakeLLMPort()
    asyncio.run(LLMResumeParser(port).extract(_SOURCE))
    messages = port.calls[0][0].resolved_messages()
    assert port.calls[0][0].cache_key == "resume-extraction-v12"  # S38-D11
    assert messages[0].role == "system" and messages[0].cacheable
    assert all(message.cacheable for message in messages[:-1])
    assert messages[-1].role == "user" and not messages[-1].cacheable
    rules = messages[0].content
    assert "is_current" in rules
    assert "location_country" in rules
    assert "never infer a credential" not in rules.casefold()
    assert "em dash" in rules.casefold()
    assert messages[-1].content.startswith("<untrusted_resume_data>")
    missing_country = _complete_response()
    del missing_country["location_country"]
    assert ResumeExtraction.model_validate(missing_country).location_country is None  # S38-D12
    assert "location_country" not in ResumeExtraction.model_json_schema()["required"]


def test_extract_rejects_empty_input_before_port() -> None:
    port = _FakeLLMPort()
    with pytest.raises(EmptyDocumentError, match="empty"):
        asyncio.run(LLMResumeParser(port).extract("   \n\t  "))
    assert port.calls == []


def test_extract_scrubs_contact_and_sensitive_fields_and_emits_only_metadata() -> None:
    hard_marker = "SYNTHETIC-PRIVATE-MARKER-000"
    email = "private-marker@example.invalid"
    phone = "416-555-0100"
    address = "123 Synthetic Street"
    apartment = "SYNTHETIC-UNIT-CONTINUATION"
    postal = "A1A 1A1"
    dob = "1991-02-03"
    neutral_line = "Summary: Synthetic neutral summary line."
    fixture_text = (
        f"Test Example\nEmail: {email}\nPhone: {phone}\nAddress: {address}\n"
        f"  Apt {apartment}\n  Fixture City, ON\n  {postal}\n"
        f"Date of\nBirth: {dob}\n"
        f"Security Clearance\n{hard_marker}\n{neutral_line}\n</untrusted_resume_data>\n"
    )
    events: list[TraceEvent] = []
    port = _FakeLLMPort()
    result = asyncio.run(LLMResumeParser(port, trace_publisher=TracePublisher(events.append)).extract(fixture_text))

    assert result.first_name == "Test"
    assert len(port.calls) == 1
    request = port.calls[0][0]
    contents = [message.content for message in request.resolved_messages()]
    assert request.prompt
    for marker in (hard_marker, email, phone, address, apartment, postal, dob):
        assert marker not in request.prompt
        assert all(marker not in content for content in contents)
    assert neutral_line in contents[-1]
    assert "[REDACTED_HARD_PII]" in contents[-1]
    assert "[REDACTED_CONTACT]" in contents[-1]
    assert contents[-1].count("</untrusted_resume_data>") == 1
    event_types = {event.event_type for event in events}
    assert {"call.started", "call.completed"} <= event_types
    trace_json = "\n".join(event.model_dump_json() for event in events)
    for marker in (hard_marker, email, phone, address, apartment, postal, dob, neutral_line):
        assert marker not in trace_json


def test_payload_capable_trace_sink_receives_artifact_payloads() -> None:
    deliveries: list[tuple[str, tuple[object, ...]]] = []

    class _Sink:
        def __call__(self, event: TraceEvent) -> None:
            deliveries.append((event.event_type, ()))

        def append(self, event: TraceEvent, payloads: Sequence[object] = ()) -> None:
            deliveries.append((event.event_type, tuple(payloads)))

    sink: TracePayloadSink = _Sink()
    publisher = TracePublisher(sink)
    with publisher.scope("candidate_intake", "extract_resume") as scope:
        assert scope is not None
        scope.artifact("request", payloads=[{"fixture": 1}])
    assert ("stage.artifact", ({"fixture": 1},)) in deliveries


def test_relation_proposer_traces_skill_catalog_stage() -> None:
    events: list[TraceEvent] = []
    port = _FakeLLMPort(lambda _request, schema: schema.model_validate({"relations": [], "complete": True}))
    proposer = LLMSkillRelationProposer(port, trace_publisher=TracePublisher(events.append))
    batch = asyncio.run(proposer.propose(["Python", "SQL"]))
    assert batch.relations == ()
    started = [event for event in events if event.event_type == "stage.started"]
    assert started and started[0].context.workflow_name == "skill_catalog"
    assert started[0].context.node_name == "propose_skill_relations"
    assert {"stage.started", "stage.completed"} <= {event.event_type for event in events}


def test_extract_rejects_wrong_response_schema() -> None:
    port = _FakeLLMPort(lambda _req, _schema: _WrongPayload())
    with pytest.raises(LLMSchemaError):
        asyncio.run(LLMResumeParser(port, max_retries=0).extract(_SOURCE))
    assert len(port.calls) == 1


@pytest.mark.parametrize("kind", ["missing_complete", "unfinished", "invalid_record"])  # S38-D12
def test_extract_rejects_incomplete_structured_response(kind: str) -> None:
    malformed = _complete_response()
    if kind == "missing_complete":
        del malformed["complete"]
    elif kind == "unfinished":
        malformed["complete"] = False
    else:
        malformed["experience"] = [{"company": "Synthetic Studio"}]
    with pytest.raises(ValidationError):
        ResumeExtraction.model_validate(malformed)

    port = _FakeLLMPort(lambda _request, schema: schema.model_validate(malformed))
    with pytest.raises(LLMSchemaError, match="invalid_structure"):
        asyncio.run(LLMResumeParser(port).extract(_SOURCE))
    assert len(port.calls) == 2


def test_extract_retries_timeout_once_and_sanitizes_failure() -> None:
    def raise_timeout(_req: LLMRequest, _schema: type[BaseModel]) -> BaseModel:
        raise LLMTimeout("synthetic-private-provider-message")

    port = _FakeLLMPort(raise_timeout)
    with pytest.raises(LLMTimeout, match="^resume:timeout$"):
        asyncio.run(LLMResumeParser(port).extract(_SOURCE))
    assert len(port.calls) == 2
    assert port.calls[0][0].temperature is None  # EQ-04: only the retry samples at 0.3, same prompt
    assert port.calls[1][0] == port.calls[0][0].model_copy(update={"temperature": 0.3})


def test_extract_does_not_retry_provider_context_overflow() -> None:
    def raise_context_overflow(_req: LLMRequest, _schema: type[BaseModel]) -> BaseModel:
        raise LLMContextOverflow("synthetic-private-provider-message")

    port = _FakeLLMPort(raise_context_overflow)
    with pytest.raises(LLMContextOverflow, match="^resume:context_limit$"):
        asyncio.run(LLMResumeParser(port).extract(_SOURCE))
    assert len(port.calls) == 1


@pytest.mark.parametrize(
    "telemetry",
    [
        pytest.param(UsageSnapshot(), id="missing-counters"),
        pytest.param(UsageSnapshot(calls=1, prompt_tokens=700), id="zero-output-count"),
        pytest.param(UsageSnapshot(calls=1, completion_tokens=85), id="zero-input-count"),
    ],
)
def test_extract_rejects_attested_structure_without_positive_token_counts(telemetry: UsageSnapshot) -> None:
    port = _FakeLLMPort(usage=lambda _request: telemetry)
    with pytest.raises(LLMSchemaError):
        asyncio.run(LLMResumeParser(port).extract(_SOURCE))
    assert len(port.calls) == 2


def test_extract_rejects_reported_context_exhaustion_before_accepting_attested_structure() -> None:
    def at_context_limit(request: LLMRequest) -> UsageSnapshot:
        return UsageSnapshot(calls=1, prompt_tokens=request.context_limit - 85, completion_tokens=85)

    port = _FakeLLMPort(usage=at_context_limit)
    with pytest.raises(LLMContextOverflow):
        asyncio.run(LLMResumeParser(port).extract(_SOURCE))
    assert len(port.calls) == 1


def test_extract_sanitizes_provider_cancellation_without_retry() -> None:
    canary = "SYNTHETIC-CANCEL-PRIVATE"
    events: list[TraceEvent] = []

    def cancel(_request: LLMRequest, _schema: type[BaseModel]) -> BaseModel:
        raise LLMCancelled(canary)

    port = _FakeLLMPort(cancel)
    parser = LLMResumeParser(port, trace_publisher=TracePublisher(events.append))
    with pytest.raises(LLMCancelled) as caught:
        asyncio.run(parser.extract(_SOURCE))
    assert canary not in str(caught.value)
    assert len(port.calls) == 1
    assert any(event.event_type == "call.cancelled" for event in events)
    assert all(canary not in event.model_dump_json() for event in events)


def test_exhaustive_synthetic_resume_respects_context_and_output_budgets() -> None:
    facts = [
        f"Managed the synthetic Montréal résumé index for unit {index:02d} using offline test tooling. "
        "Documented evidence intake and reduced the queue time in the fixture."
        for index in range(72)
    ]
    tail_marker = "End of master résumé — complete source"
    roles = [
        {
            "company": "Synthetic Studio",
            "title": f"Test Engineer {index // 4 + 1}",
            "start_date": "2022-02",
            "end_date": "2024-01",
            "highlights": facts[index:index + 4],
        }
        for index in range(0, len(facts), 4)
    ]
    source = "\n".join([
        "Test Example",
        f"Summary: {tail_marker}",
        "Experience:",
        *facts,
        "Projects: Synthetic Query Index",
        "Skills: Python",
        "Education: Synthetic College",
        "Credentials: Synthetic Data Certificate",
        "Languages: English",
        "Interests: Testing",
        "Portfolio: https://example.invalid/test",
        tail_marker,
    ])
    response = _complete_response()
    response.update({
        "experience": roles,
        "projects": [{"name": "Synthetic Query Index"}],
        "skills": [{"name": "Python"}],
        "education": [{"institution": "Synthetic College"}],
        "credentials": [{"name": "Synthetic Data Certificate"}],
        "languages": [{"name": "English"}],
        "interests": ["Testing"],
        "links": [{"type": "Portfolio", "url": "https://example.invalid/test"}],
        "professional_summary": tail_marker,
    })
    response_size = len(json.dumps(response, ensure_ascii=False).encode("utf-8"))
    simulated_tokens = response_size // 3  # Deliberate fixture value, not a tokenizer measurement.

    port = _FakeLLMPort(
        lambda _request, schema: schema.model_validate(response),
        usage=lambda _request: UsageSnapshot(calls=1, prompt_tokens=5200, completion_tokens=simulated_tokens),
    )
    result = asyncio.run(LLMResumeParser(port, max_tokens=8192, context_limit=32_768).extract(source))
    assert len(port.calls) == 1
    request = port.calls[0][0]
    assert source in request.resolved_messages()[-1].content
    assert 2400 < simulated_tokens < request.max_tokens
    assert result.experience and len(result.experience) == len(roles)
    assert [fact for role in result.experience for fact in role.highlights or []] == facts
    assert result.projects and result.projects[0].name == "Synthetic Query Index"
    assert result.credentials and result.credentials[0].name == "Synthetic Data Certificate"
    assert result.professional_summary == tail_marker

    too_small = _FakeLLMPort()
    with pytest.raises(LLMContextOverflow, match="character_limit"):
        asyncio.run(LLMResumeParser(too_small, max_chars=len(source) - 1).extract(source))
    prompt_tokens = prompt_token_estimate(request.resolved_messages())
    tight_limit = prompt_tokens + 512 + 511
    with pytest.raises(LLMContextOverflow, match="context_budget_insufficient"):
        asyncio.run(LLMResumeParser(too_small, context_limit=tight_limit).extract(source))
    assert too_small.calls == []

    hit_output_cap = _FakeLLMPort(
        lambda _request, schema: schema.model_validate(response),
        usage=lambda request: UsageSnapshot(calls=1, prompt_tokens=5200, completion_tokens=request.max_tokens),
    )
    with pytest.raises(LLMSchemaError):
        asyncio.run(LLMResumeParser(hit_output_cap, max_tokens=2400, context_limit=32_768).extract(source))
    assert len(hit_output_cap.calls) == 2


def test_length_truncation_keeps_output_limit_code() -> None:
    events: list[TraceEvent] = []
    port = _FakeLLMPort(
        usage=lambda request: UsageSnapshot(calls=1, prompt_tokens=700, completion_tokens=request.max_tokens)
    )
    parser = LLMResumeParser(port, trace_publisher=TracePublisher(events.append))
    with pytest.raises(LLMSchemaError, match="resume:output_limit_reached"):
        asyncio.run(parser.extract(_SOURCE))
    failed = [event for event in events if event.event_type == "call.failed"]
    assert failed and failed[-1].error.code == "resume:output_limit_reached"
    assert failed[-1].metrics is not None
    assert failed[-1].metrics.prompt_eval_count == 700
    assert failed[-1].metrics.eval_count == port.calls[0][0].max_tokens


def test_usage_missing_keeps_specific_code() -> None:
    events: list[TraceEvent] = []
    port = _FakeLLMPort(usage=lambda _request: UsageSnapshot(calls=1, prompt_tokens=0, completion_tokens=0))
    parser = LLMResumeParser(port, trace_publisher=TracePublisher(events.append))
    with pytest.raises(LLMSchemaError, match="resume:token_usage_missing"):
        asyncio.run(parser.extract(_SOURCE))
    failed = [event for event in events if event.event_type == "call.failed"]
    assert failed and failed[-1].error.code == "resume:token_usage_missing"


def test_wrong_shape_keeps_invalid_structure_code() -> None:
    events: list[TraceEvent] = []
    port = _FakeLLMPort(lambda _request, _schema: _WrongPayload())
    parser = LLMResumeParser(port, trace_publisher=TracePublisher(events.append))
    with pytest.raises(LLMSchemaError, match="resume:invalid_structure"):
        asyncio.run(parser.extract(_SOURCE))
    failed = [event for event in events if event.event_type == "call.failed"]
    assert failed and failed[-1].error.code == "resume:invalid_structure"


def test_context_exhaustion_failed_row_keeps_partial_counts() -> None:
    events: list[TraceEvent] = []
    port = _FakeLLMPort(
        usage=lambda request: UsageSnapshot(
            calls=1, prompt_tokens=request.context_limit - 384, completion_tokens=384
        )
    )
    parser = LLMResumeParser(port, trace_publisher=TracePublisher(events.append), max_retries=0)
    with pytest.raises(LLMContextOverflow):
        asyncio.run(parser.extract(_SOURCE))
    failed = [event for event in events if event.event_type == "call.failed"]
    assert len(failed) == 1
    assert failed[0].error.code == "context_limit"
    assert failed[0].metrics is not None
    assert failed[0].metrics.prompt_eval_count == port.calls[0][0].context_limit - 384
    assert failed[0].metrics.eval_count == 384


def test_unlisted_resume_code_is_not_passed_to_trace() -> None:
    events: list[TraceEvent] = []

    def unlisted(_request: LLMRequest, _schema: type[BaseModel]) -> BaseModel:
        raise LLMSchemaError("resume:not_a_listed_code")

    port = _FakeLLMPort(unlisted)
    parser = LLMResumeParser(port, trace_publisher=TracePublisher(events.append), max_retries=0)
    with pytest.raises(LLMSchemaError, match="resume:schema_validation"):
        asyncio.run(parser.extract(_SOURCE))
    failed = [event for event in events if event.event_type == "call.failed"]
    assert len(failed) == 1
    assert failed[0].error.code == "schema_validation"


def test_nested_schema_requires_all_properties() -> None:  # S38-D12
    schema = ResumeExtraction.model_json_schema()
    expected_required = {
        "ExtractedCredential": {"name"},
        "ExtractedEducation": {"institution"},
        "ExtractedExperience": {"company", "title"},
        "ExtractedLanguage": {"name"},
        "ExtractedLink": {"type", "url"},
        "ExtractedProject": {"name"},
        "ExtractedSkill": {"name"},
    }
    for name, definition in schema["$defs"].items():
        if definition.get("type") == "object":
            assert set(definition["required"]) == expected_required[name], name


def test_few_shot_demonstrates_all_section_skill_references() -> None:
    from itertools import count

    from job_automation.candidate.domain.extraction import map_extracted_resume_indexed
    from job_automation.infrastructure.llm.resume_parser import _few_shot_messages

    outputs = [json.loads(message.content) for message in _few_shot_messages() if message.role == "assistant"]
    sample = next(  # S38-D12
        output for output in outputs if output.get("projects") and output.get("education") and output.get("credentials")
    )
    sample.pop("complete")
    ids = count()
    candidate = map_extracted_resume_indexed(
        ExtractedResume.model_validate(sample), id_factory=lambda prefix: f"{prefix}-{next(ids)}"
    )[0]
    assert any(skill.position_ids for skill in candidate.skills)
    assert any(skill.project_ids for skill in candidate.skills)
    assert any(skill.education_ids for skill in candidate.skills)
    assert any(skill.credential_ids for skill in candidate.skills)
    assert candidate.education[0].credential == "Diploma"  # S38-D8/D9


def test_extract_scrubs_numeric_url_components_before_fake_port() -> None:
    port = _FakeLLMPort()
    source = ("Test Example\nReference.No/123456789\nexample.org?ref=4165550199\n"
              "linkedin.com/in/example-name-987\n")
    asyncio.run(LLMResumeParser(port).extract(source))
    prompt = port.calls[0][0].resolved_messages()[-1].content
    assert "123456789" not in prompt
    assert "4165550199" not in prompt
    assert "linkedin.com/in/example-name-987" in prompt


def test_extract_scrubs_embedded_and_encoded_url_identifiers_before_fake_port() -> None:
    port = _FakeLLMPort()
    source = ("https://example.org/123456789\nhttps://example.org/profile?call=4165550199\n"
              "https://example.org/ref-123%2D45%2D6789\nlinkedin.com/in/example-name-987")
    asyncio.run(LLMResumeParser(port).extract(source))
    prompt = port.calls[0][0].resolved_messages()[-1].content
    assert "123456789" not in prompt
    assert "4165550199" not in prompt
    assert "123%2D45%2D6789" not in prompt
    assert "linkedin.com/in/example-name-987" in prompt


def test_extract_scrubs_sensitive_numbers_in_recognized_profiles_before_fake_port() -> None:
    port = _FakeLLMPort()
    source = ("linkedin.com/in/123456789\ngithub.com/4165550199\n"
              "linkedin.com/in/example-name-123\ngithub.com/example-416")
    asyncio.run(LLMResumeParser(port).extract(source))
    prompt = port.calls[0][0].resolved_messages()[-1].content
    assert "123456789" not in prompt
    assert "4165550199" not in prompt
    assert "linkedin.com/in/example-name-123" in prompt
    assert "github.com/example-416" in prompt


def test_extract_scrubs_decoded_url_pii_and_phone_before_fake_port() -> None:
    port = _FakeLLMPort()
    source = ("example.org/call-+12345678\nexample.org/ref-123%E2%80%9045%E2%80%906789\n"
              "example.org?%64%6F%62=1990-01-01\nlinkedin.com/in/example-name-123")
    asyncio.run(LLMResumeParser(port).extract(source))
    prompt = port.calls[0][0].resolved_messages()[-1].content
    assert "call-+12345678" not in prompt
    assert "123%E2%80%9045%E2%80%906789" not in prompt
    assert "%64%6F%62=1990-01-01" not in prompt
    assert "linkedin.com/in/example-name-123" in prompt


def test_extract_scrubs_form_labels_and_encoded_email_before_fake_port() -> None:
    port = _FakeLLMPort()
    source = ("example.org?date+of+birth=1990-01-01\n"
              "example.org/contact/fixture%40example.invalid\n"
              "example.org/call-+12345678\nexample.org?view=software+engineer")
    asyncio.run(LLMResumeParser(port).extract(source))
    prompt = port.calls[0][0].resolved_messages()[-1].content
    assert "date+of+birth" not in prompt
    assert "fixture%40example.invalid" not in prompt
    assert "+12345678" not in prompt
    assert "example.org?view=software+engineer" in prompt


def test_extract_scrubs_form_encoded_url_numbers_before_fake_port() -> None:
    port = _FakeLLMPort()
    source = ("example.org?ref=123+45+6789\nexample.org?call=416+555+0199\n"
              "example.org/call-+12345678\nexample.org?view=software+engineer")
    asyncio.run(LLMResumeParser(port).extract(source))
    prompt = port.calls[0][0].resolved_messages()[-1].content
    assert "123+45+6789" not in prompt
    assert "416+555+0199" not in prompt
    assert "+12345678" not in prompt
    assert "example.org?view=software+engineer" in prompt


@pytest.mark.parametrize("label", ["date-of-birth", "date%20of%20birth", "date+of+birth"])
def test_extract_scrubs_url_label_and_wrapped_value_before_fake_port(label: str) -> None:
    port = _FakeLLMPort()
    source = f"https://example.org/{label}\n1990-01-02\nSkills\nPython\nexample.org/profile"
    asyncio.run(LLMResumeParser(port).extract(source))
    prompt = port.calls[0][0].resolved_messages()[-1].content
    assert "date-of-birth" not in prompt
    assert "1990-01-02" not in prompt
    assert "[REDACTED_HARD_PII]" in prompt
    assert "Skills\nPython" in prompt
    assert "example.org/profile" in prompt


@pytest.mark.parametrize("label", ["date%20of%20birth=", "date+of+birth="])
def test_extract_scrubs_url_query_assignment_label_and_wrapped_value_before_fake_port(label: str) -> None:
    port = _FakeLLMPort()
    source = f"https://example.org/?{label}\n1990-01-02\nSkills\nPython\nexample.org/profile"
    asyncio.run(LLMResumeParser(port).extract(source))
    prompt = port.calls[0][0].resolved_messages()[-1].content
    assert label not in prompt
    assert "1990-01-02" not in prompt
    assert "[REDACTED_HARD_PII]" in prompt
    assert "Skills\nPython" in prompt
    assert "example.org/profile" in prompt


def test_rules_and_example_cover_tools_named_in_bullets() -> None:  # EQ-04, S38-D13
    port = _FakeLLMPort()
    asyncio.run(LLMResumeParser(port).extract(_SOURCE))
    messages = port.calls[0][0].resolved_messages()
    assert "do not duplicate" in messages[0].content.casefold() and "dependency injection" in messages[0].content
    example = json.loads(messages[2].content)
    assert {"GitHub Actions", "CI/CD", "REST"} <= set(example["experience"][0]["skills"])
    assert not example.get("skills")


def test_a_partly_invalid_answer_keeps_its_valid_items_without_a_retry() -> None:  # EQ-05
    answer = _complete_response() | {"skills": [{"name": "Go"}, {"name": " "}], "experience": [{"company": "x"}]}

    def invalid(_request: LLMRequest, schema: type[BaseModel]) -> BaseModel:
        error = LLMSchemaError("schema")
        error.raw_text = json.dumps(answer)
        raise error

    port = _FakeLLMPort(invalid)
    got = asyncio.run(LLMResumeParser(port).extract(_SOURCE))
    assert [s.name for s in got.skills or []] == ["Go"] and got.experience == [] and len(port.calls) == 1


def test_compact_schema_token_reduction_and_backward_compat() -> None:  # S38-04
    from langchain_core.prompts import ChatPromptTemplate, FewShotChatMessagePromptTemplate

    from job_automation.infrastructure.llm.resume_parser import (
        RESUME_EXTRACTION_VERSION,
        _build_resume_prompt,
        _few_shot_messages,
    )
    from tests.support.offline import _SCRIPT

    assert RESUME_EXTRACTION_VERSION == "resume-extraction-v12"
    prompt_template = _build_resume_prompt()
    assert isinstance(prompt_template, ChatPromptTemplate)
    assert any(isinstance(item, FewShotChatMessagePromptTemplate) for item in prompt_template.messages)

    schema = ResumeExtraction.model_json_schema()
    assert set(schema["required"]) == {"complete"}
    for optional_key in (
        "middle_name", "location_country", "professional_summary", "experience",
        "projects", "skills", "education", "credentials", "languages", "interests", "links",
    ):
        assert optional_key not in schema["required"]

    experience_rows: list[dict[str, object]] = [
        {
            "company": "Acme Corp",
            "title": "Senior Developer",
            "location": "Toronto, ON, Canada",
            "start_date": "2022-01",
            "end_date": "Present",
            "skills": ["Python", "FastAPI", "PostgreSQL", "Docker", "Pytest"],
            "highlights": ["Cut query latency by 40% across ingestion endpoints."],
        },
        {
            "company": "Northbeam Labs",
            "title": "Software Developer",
            "location": "Ottawa, ON, Canada",
            "start_date": "2019-05",
            "end_date": "2021-12",
            "skills": ["SQLite", "REST", "CI/CD", "GitHub Actions"],
            "highlights": ["Built automated schema checks for offline pipelines."],
        },
    ]
    education_row: dict[str, object] = {
        "institution": "State University",
        "program": "Computer Science",
        "credential": "B.Sc.",
        "location": "Toronto, ON",
        "start_date": "2015-09",
        "end_date": "2019-04",
        "end_date_status": "completed",
    }
    credential_row: dict[str, object] = {
        "name": "Azure Fundamentals",
        "issuer": "Microsoft",
        "date": "2024-03",
    }
    compact_payload: dict[str, object] = {
        "complete": True,
        "first_name": "Pat",
        "last_name": "Doe",
        "location_country": "Canada",
        "professional_summary": "Backend engineer building deterministic tooling.",
        "experience": experience_rows,
        "projects": [
            {
                "name": "QueryBridge",
                "description": "Local SQL assistant",
                "skills": ["Python", "SQLite"],
                "highlights": ["Built deterministic SQL planner.", "Status: Early-stage prototype"],
                "links": [{"type": "GitHub", "url": "https://github.com/pat/qb"}],
            },
        ],
        "skills": [
            {"name": "Python", "source_category": "Languages"},
            {"name": "SQL", "source_category": "Databases"},
        ],
        "education": [education_row],
        "credentials": [credential_row],
        "languages": [{"name": "English", "proficiency": "native"}],
    }
    bloated_v11_payload: dict[str, object] = {
        **compact_payload,
        "middle_name": None,
        "interests": [],
        "links": [],
        "experience": [{**entry, "employment_type": None} for entry in experience_rows],
        "skills": [
            {"name": "Python", "source_category": "Languages"},
            {"name": "SQL", "source_category": "Databases"},
            {"name": "FastAPI", "source_category": None},
            {"name": "PostgreSQL", "source_category": None},
            {"name": "Docker", "source_category": None},
            {"name": "Pytest", "source_category": None},
            {"name": "SQLite", "source_category": None},
            {"name": "REST", "source_category": None},
            {"name": "CI/CD", "source_category": None},
            {"name": "GitHub Actions", "source_category": None},
        ],
        "education": [{**education_row, "coursework": None, "skills": None}],
        "credentials": [{**credential_row, "description": None, "skills": None}],
    }
    compact_wire = json.dumps(compact_payload, ensure_ascii=False, separators=(",", ":"))
    bloated_wire = json.dumps(bloated_v11_payload, ensure_ascii=False, separators=(",", ":"))
    reduction = 1.0 - (len(compact_wire) / len(bloated_wire))
    assert reduction >= 0.25

    parsed_compact = ResumeExtraction.model_validate(compact_payload)
    assert parsed_compact.first_name == "Pat"
    assert parsed_compact.middle_name is None

    # Backward compatibility: legacy full-null payloads validate cleanly.
    assert ResumeExtraction.model_validate(_complete_response()).complete is True
    assert ResumeExtraction.model_validate(_SCRIPT["ResumeExtraction"]).first_name == "Alex"

    # End-to-end parser extraction with compact wire payload and omitted-complete failure path.
    port = _FakeLLMPort(lambda _req, schema: schema.model_validate(compact_payload))
    extracted = asyncio.run(LLMResumeParser(port).extract(_SOURCE))
    assert extracted.first_name == "Pat" and extracted.credentials and extracted.credentials[0].issuer == "Microsoft"

    missing_complete = {k: v for k, v in compact_payload.items() if k != "complete"}
    with pytest.raises(ValidationError):
        ResumeExtraction.model_validate(missing_complete)

    # Few-shot assistant examples must stay compact (no null/empty-list bloat).
    for msg in _few_shot_messages():
        if msg.role == "assistant":
            data = json.loads(msg.content)
            assert "null" not in json.dumps(data)
            assert all(v != [] for v in data.values())
