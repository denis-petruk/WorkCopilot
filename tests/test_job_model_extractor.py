"""One-call job model extraction over chunk text only (S11-06, S11-07)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from pydantic import BaseModel, ValidationError

from job_automation.infrastructure.llm.job_inference import CHUNK_HINTS, LLMJobModelExtractor
from job_automation.infrastructure.llm.ollama import _parse_structured
from job_automation.jobs.pipeline import JobChunks, JobModel
from job_automation.shared.errors import ExtractionInvalid
from job_automation.shared.llm import (
    LLMCancelled,
    LLMError,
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

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        self.requests.append(request)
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
        "title": "Python Developer",
        "company": "Example Payments",
        "required_skills": [{"name": "Python", "min_years": 3}],
        "requirements": [LONG, "- 3+ years of Python"],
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
    assert model.requirements[0] == LONG and len(LONG) > 900
    assert (model.countries, model.sponsorship, model.clearance_required, model.preferred_skills) == ((), "", False, ())
    assert model == JobModel.model_validate(json.loads(model.model_dump_json()))


@pytest.mark.parametrize(
    ("port", "code"),
    [
        (_Port({"title": "x", "unexpected": 1}), "schema"),
        (_Port(error=LLMError("down")), "llm"),
        (_Port(payload(preferred_skills=[" "])), "schema"),
    ],
)
def test_invalid_output_is_extraction_invalid_after_one_call(port: _Port, code: str) -> None:  # S11-06
    with pytest.raises(ExtractionInvalid) as error:
        asyncio.run(LLMJobModelExtractor(port).extract(CHUNKS))
    assert (error.value.code, len(port.requests)) == (code, 1)


def test_cancellation_is_not_a_skip() -> None:  # S11-06
    with pytest.raises(LLMCancelled):
        asyncio.run(LLMJobModelExtractor(_Port(error=LLMCancelled("stop"))).extract(CHUNKS))


def test_context_overflow_is_extraction_invalid_without_a_call() -> None:  # S11-06
    port = _Port(payload())
    with pytest.raises(ExtractionInvalid) as error:
        asyncio.run(LLMJobModelExtractor(port, max_tokens=1500, context_limit=300).extract(CHUNKS))
    assert (error.value.code, port.requests) == ("llm", [])


def _messages(chunks: JobChunks) -> tuple[LLMMessage, ...]:
    port = _Port(payload(requirements=[]))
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


def test_invalid_output_raises_once_no_second_call() -> None:  # SCE-04
    port = _Port({"title": "x", "unexpected": 1})
    with pytest.raises(ExtractionInvalid):
        asyncio.run(LLMJobModelExtractor(port).extract(CHUNKS))
    assert len(port.requests) == 1


def test_rules_name_every_job_model_field() -> None:  # FEP-01
    system = _messages(CHUNKS)[0]
    assert system.role == "system"
    assert all(name in system.content for name in [*JobModel.model_fields, "unlabeled"])


def test_example_output_is_valid_and_verbatim() -> None:  # FEP-01
    *_, example_in, example_out, _ = _messages(CHUNKS)
    example = JobChunks.model_validate_json(_untagged(example_in.content))
    model = JobModel.model_validate_json(example_out.content)
    source = "\n".join(example.model_dump().values())
    assert example.unlabeled and model.requirements
    assert all(item in source for item in model.requirements)
    assert any(item in example.unlabeled for item in model.requirements)


def test_unlabeled_requirement_passes_verbatim_check() -> None:  # FEP-04
    chunks = JobChunks(unlabeled="We move fast.\nMust hold a valid Canadian work permit.")
    port = _Port(payload(requirements=["Must hold a valid Canadian work permit."]))
    model = asyncio.run(LLMJobModelExtractor(port).extract(chunks))
    assert model.requirements == ("Must hold a valid Canadian work permit.",)


def test_empty_model_is_invalid() -> None:  # FRF-03
    port = _Port({})
    with pytest.raises(ExtractionInvalid) as error:
        asyncio.run(LLMJobModelExtractor(port).extract(CHUNKS))
    assert (error.value.code, len(port.requests)) == ("empty", 1)


def test_non_verbatim_requirement_is_dropped() -> None:  # FRF-04
    chunks = JobChunks(requirements="Requirements\n-\n3+ years of Python\n- Strong SQL")
    port = _Port(payload(requirements=["- 3+ years of Python", "Strong ledger skills", " "]))
    model = asyncio.run(LLMJobModelExtractor(port).extract(chunks))
    assert model.requirements == ("- 3+ years of Python",)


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
