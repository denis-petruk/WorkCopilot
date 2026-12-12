"""One-call job model extraction over chunk text only (S11-06, S11-07)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from pydantic import BaseModel, ValidationError

from job_automation.infrastructure.llm.job_inference import CHUNK_HINTS, JobModelExtraction, LLMJobModelExtractor
from job_automation.infrastructure.llm.ollama import _parse_structured
from job_automation.jobs.pipeline import JobChunks, JobModel, evidence_lines
from job_automation.shared.errors import ExtractionInvalid
from job_automation.shared.llm import (
    LLMCancelled,
    LLMMessage,
    LLMRequest,
    LLMResult,
    LLMSchemaError,
    UsageSnapshot,
)

LONG = "- Must have " + "hands-on experience operating synthetic payment ledgers at scale " * 14
CHUNKS = JobChunks(
    about_company="Who we are\nExample Payments builds synthetic billing tools.",
    requirements="Requirements\n" + LONG + "\n- 3+ years of Python",
    keywords="Python",
)


class _Port:
    def __init__(self, payload: object = None, error: Exception | None = None) -> None:
        self.payload, self.error, self.requests = payload, error, list[LLMRequest]()
        self.schemas = list[type[BaseModel]]()

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        self.requests.append(request)
        self.schemas.append(schema)
        if self.error is not None:
            raise self.error
        try:
            parsed = schema.model_validate(self.payload)
        except ValidationError as exc:
            raise LLMSchemaError("schema") from exc
        usage = UsageSnapshot(calls=1, prompt_tokens=12, completion_tokens=8)
        return LLMResult(request_id=request.request_id, parsed=parsed, model_name="fake", usage=usage)


def payload(**overrides: object) -> dict[str, object]:
    values: dict[str, object] = {
        "required_skills": [{"name": "Python", "min_years": 3}],
    }
    return values | overrides


def test_one_call_with_tagged_chunks_and_one_shot() -> None:  # S11-06
    port = _Port(payload())
    model = asyncio.run(LLMJobModelExtractor(port).extract(CHUNKS))
    assert len(port.requests) == 1
    *_, example_in, example_out, user = port.requests[0].messages
    assert (example_in.role, example_out.role, user.role) == ("user", "assistant", "user")
    assert user.content == f"<untrusted_job_chunks>\n{CHUNKS.model_dump_json()}\n</untrusted_job_chunks>"
    assert "<" not in user.content.split("\n", 1)[1].rsplit("\n", 1)[0]
    assert model.required_skills[0].min_years == 3


def test_requirements_stay_verbatim_and_absent_fields_empty() -> None:  # S11-07
    model = asyncio.run(LLMJobModelExtractor(_Port(payload())).extract(CHUNKS))
    assert LONG not in model.requirements and model.requirements == ("- 3+ years of Python",)
    assert (model.countries, model.sponsorship, model.clearance_required, model.preferred_skills) == ((), "", False, ())
    assert model == JobModel.model_validate(json.loads(model.model_dump_json()))


@pytest.mark.parametrize(
    ("port", "code", "calls"),
    [(_Port({"title": "x", "unexpected": 1}), "schema", 2)],
)
def test_invalid_output_is_extraction_invalid_after_the_calls(port: _Port, code: str, calls: int) -> None:  # S11-06
    with pytest.raises(ExtractionInvalid) as error:
        asyncio.run(LLMJobModelExtractor(port).extract(CHUNKS))
    assert (error.value.code, len(port.requests)) == (code, calls)


def test_cancellation_is_not_a_skip() -> None:  # S11-06
    with pytest.raises(LLMCancelled):
        asyncio.run(LLMJobModelExtractor(_Port(error=LLMCancelled("stop"))).extract(CHUNKS))


def _messages(chunks: JobChunks) -> tuple[LLMMessage, ...]:
    port = _Port(payload())
    asyncio.run(LLMJobModelExtractor(port).extract(chunks))
    return port.requests[0].messages


def _untagged(content: str) -> str:
    return content.removeprefix("<untrusted_job_chunks>\n").removesuffix("\n</untrusted_job_chunks>")


def test_prefix_is_byte_identical_across_postings() -> None:  # FEP-02
    *first, user = _messages(CHUNKS)
    *second, _ = _messages(JobChunks(unlabeled="Synthetic other posting", keywords="Go"))
    assert first == second and len(first) >= 3
    assert all(message.cacheable for message in first) and not user.cacheable
    assert sum(len(message.content) for message in first) <= 3000
    assert JobChunks.model_validate_json(_untagged(user.content)) == CHUNKS


def test_chunk_hints_keys_match_job_chunks() -> None:  # SCE-02
    assert set(CHUNK_HINTS) == set(JobChunks.model_fields)


def test_static_prefix_identical_across_postings_and_le_3000() -> None:  # SCE-02
    *first, user = _messages(CHUNKS)
    *second, _ = _messages(JobChunks(unlabeled="Synthetic other posting", keywords="Go", skills="Rust"))
    assert first == second
    assert sum(len(message.content) for message in first) <= 3000
    assert not user.cacheable and user.content.startswith("<untrusted_job_chunks>")


def test_prompt_lists_hint_per_chunk_key() -> None:  # SCE-02
    system = _messages(CHUNKS)[0].content
    assert all(f"{key}: {hint}" in system for key, hint in CHUNK_HINTS.items())


def test_rules_name_every_job_model_field() -> None:  # FEP-01
    system = _messages(CHUNKS)[0]
    assert system.role == "system"
    assert all(name in system.content for name in [*JobModelExtraction.model_fields, "unlabeled"])


def test_example_output_is_valid_and_verbatim() -> None:  # FEP-01
    *_, example_in, example_out, _ = _messages(CHUNKS)
    example = JobChunks.model_validate_json(_untagged(example_in.content))
    JobModelExtraction.model_validate_json(example_out.content)
    assert example.unlabeled


def test_empty_model_is_invalid() -> None:  # FRF-03
    port = _Port({})
    with pytest.raises(ExtractionInvalid) as error:
        asyncio.run(LLMJobModelExtractor(port).extract(CHUNKS))
    assert (error.value.code, len(port.requests)) == ("empty", 2)


def test_v6_payload() -> None:  # JE-01
    port = _Port(payload())
    asyncio.run(LLMJobModelExtractor(port).extract(CHUNKS))
    request, dropped = port.requests[0], {"title", "company", "about_company", "requirements"}
    system, example_out = request.messages[0].content, json.loads(request.messages[-2].content)
    assert request.cache_key == "job-model-extract-v6"
    assert not dropped & set(port.schemas[0].model_json_schema()["properties"])
    assert not dropped & set(example_out) and "countries" in example_out
    assert not any(f"- {key}:" in system.split("Chunk keys")[0] for key in dropped)


def test_v6_fills() -> None:  # JE-01
    model = asyncio.run(LLMJobModelExtractor(_Port(payload())).extract(CHUNKS))
    assert (model.title, model.company) == ("", "") and model.requirements == ("- 3+ years of Python",)


@pytest.mark.parametrize("key", ["title", "company", "requirements"])
def test_v6_echo_key(key: str) -> None:  # JE-01
    port = _Port(payload() | {key: "x"})
    with pytest.raises(ExtractionInvalid) as error:
        asyncio.run(LLMJobModelExtractor(port).extract(CHUNKS))
    assert (error.value.code, len(port.requests)) == ("schema", 2)


def test_schema_failure_keeps_the_raw_answer() -> None:  # FRF-04
    with pytest.raises(LLMSchemaError) as schema_error:
        _parse_structured({"parsed": None, "raw": SimpleNamespace(content='{"title": 1')}, JobModel)
    port = _Port(error=schema_error.value)
    with pytest.raises(ExtractionInvalid) as error:
        asyncio.run(LLMJobModelExtractor(port).extract(CHUNKS))
    assert (error.value.code, error.value.raw) == ("schema", '{"title": 1')


@pytest.mark.parametrize("degree", [None, "bachelor degree"])
def test_degree_null_or_phrase_validates(degree: str | None) -> None:  # SCE-01
    assert JobModel.model_validate(payload(degree=degree)).degree == degree


def test_evidence_lines_recovers_administrative_cue_lines() -> None:  # S18-02
    chunks = JobChunks(
        requirements="- Must be authorized to work in the US\n- We do not sponsor visas for this role\n"
        "- Active security clearance\n- Bachelor's degree in CS\n- Other"
    )
    model = JobModel(countries=("US",), sponsorship="not_offered", clearance_required=True, degree="Bachelor's")
    got = evidence_lines(model, chunks).requirements
    assert got == (
        "- Must be authorized to work in the US",
        "- We do not sponsor visas for this role",
        "- Active security clearance",
        "- Bachelor's degree in CS",
    )


def test_evidence_lines_administrative_fields_unset_is_a_no_op() -> None:  # S18-02
    chunks = JobChunks(requirements="- authorized to work\n- sponsor\n- clearance\n- degree")
    assert evidence_lines(JobModel(), chunks).requirements == ()
