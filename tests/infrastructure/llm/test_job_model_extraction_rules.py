"""Job model extraction: temperature, any-of groups, evidence lines and retry."""

from __future__ import annotations

import asyncio
import json

import pytest
from pydantic import BaseModel

from job_automation.entrypoints.config import AppSettings
from job_automation.infrastructure.llm.job_inference import JOB_MODEL_VERSION, LLMJobModelExtractor
from job_automation.infrastructure.llm.ollama import OllamaLLMAdapter
from job_automation.jobs.application.pipeline import model_requirements
from job_automation.jobs.domain.models import JobModel, SkillReq
from job_automation.jobs.domain.policies import evidence_lines
from job_automation.jobs.ports import JobChunks
from job_automation.shared.errors import ExtractionInvalid
from job_automation.shared.ids import RequestId
from job_automation.shared.llm import (
    LLMPriority,
    LLMRequest,
    LLMResult,
    LLMSchemaError,
    UsageSnapshot,
)
from tests.support.job_extraction_fakes import _Doc


def _request(temperature: float | None) -> LLMRequest:
    return LLMRequest(
        request_id=RequestId("r"), prompt="p", schema_name="S", model_role="MODEL_EXTRACT",
        priority=LLMPriority.APPLICATION, max_tokens=64, timeout_s=5.0, temperature=temperature,
    )


def test_request_temperature_overrides_settings_and_the_runnable_cache_key() -> None:
    adapter = OllamaLLMAdapter(AppSettings(), "MODEL_EXTRACT")
    default, retry = (adapter._build_runnable("m", _Doc, _request(t)) for t in (None, 0.3))
    assert default is not retry and len(adapter._runnable_cache) == 2
    assert 0.3 in next(reversed(adapter._runnable_cache))
    assert adapter._build_runnable("m", _Doc, _request(0.3)) is retry


def _groups(model: JobModel) -> list[tuple[str, str, tuple[str, ...]]]:
    return [(g.importance, g.operator, tuple(t.name for t in g.terms)) for g in model_requirements(model).professional]


def test_alternatives_line_becomes_one_any_of_group() -> None:  # EQ-01
    model = JobModel(
        required_skills=(SkillReq(name="Go"), SkillReq(name="Rust"), SkillReq(name="Zig"), SkillReq(name="SQL")),
        preferred_skills=("Redis", "Kafka"),
        requirements=("- Experience with Go, Rust or Zig", "- Strong SQL knowledge", "Frameworks such as Redis, Kafka"),
    )
    got = _groups(model)
    assert ("required", "any_of", ("Go", "Rust", "Zig")) in got and ("preferred", "any_of", ("Redis", "Kafka")) in got
    assert ("required", "all_of", ("SQL",)) in got


def test_and_lines_and_postings_without_a_cue_stay_all_of() -> None:  # EQ-01
    model = JobModel(
        required_skills=(SkillReq(name="Go"), SkillReq(name="SQL")), requirements=("Strong Go and SQL",)
    )
    assert _groups(model) == [("required", "all_of", ("Go",)), ("required", "all_of", ("SQL",))]


def test_a_word_that_merely_starts_with_or_is_not_an_alternatives_cue() -> None:  # EQ-01
    model = JobModel(
        required_skills=(SkillReq(name="Python"), SkillReq(name="Oracle")),
        requirements=("Experience with Python and Oracle",),
    )
    assert _groups(model) == [("required", "all_of", ("Python",)), ("required", "all_of", ("Oracle",))]


def test_evidence_is_the_full_requirement_line_and_falls_back_to_the_name() -> None:  # EQ-02
    model = JobModel(
        min_years=5, required_skills=(SkillReq(name="Go"), SkillReq(name="Rust")),
        requirements=("Go is welcome in the long form of this line", "Go required", "- 5+ years of backend work"),
    )
    found = model_requirements(model)
    quotes = {t.name: t.evidence.quote for g in found.professional for t in g.terms}
    assert quotes == {"Go": "Go required", "Rust": "Rust"}  # shortest supporting line; old job.json keeps the name
    assert found.experience[0].evidence.quote == "- 5+ years of backend work"


def test_evidence_lines_adds_the_shortest_chunk_line_and_the_years_line() -> None:  # EQ-02
    chunks = JobChunks(
        requirements="Requirements\n- Experience with Go, Rust or Zig\n- 3 years of Go\n- 5+ years in the field",
        unlabeled="Go\nRust is great",
    )
    model = JobModel(min_years=5, required_skills=(SkillReq(name="Go"), SkillReq(name="Rust")))
    got = evidence_lines(model, chunks).requirements
    assert got == ("Go", "Rust is great", "- 5+ years in the field")  # shortest line per name, the years line


class _Scripted:
    """Answers in order: a dict is a model answer (invalid ones raise like the adapter), an Exception is raised."""

    def __init__(self, *answers: object) -> None:
        self.answers, self.requests = list(answers), list[LLMRequest]()

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        self.requests.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        try:
            parsed = schema.model_validate(answer)
        except ValueError as exc:
            error = LLMSchemaError("schema")
            error.raw_text = json.dumps(answer)
            raise error from exc
        return LLMResult(
            request_id=request.request_id, parsed=parsed, model_name="f",
            usage=UsageSnapshot(calls=1, prompt_tokens=1, completion_tokens=1),
        )  # fmt: skip


_CHUNKS = JobChunks(requirements="Requirements\n- Experience with Go, Rust or Zig\n- 5+ years of Go")


_GOOD = {"required_skills": [{"name": "Go"}, {"name": "Rust"}]}


def _extract(port: _Scripted) -> JobModel:
    return asyncio.run(LLMJobModelExtractor(port).extract(_CHUNKS))


def test_prompt_version_and_alternatives_rule() -> None:
    port = _Scripted(_GOOD)
    _extract(port)
    system, *_ = port.requests[0].messages
    assert JOB_MODEL_VERSION == "job-model-extract-v8" and "list every name" in system.content
    assert "or Micronaut" in port.requests[0].messages[1].content


def test_a_bad_item_is_dropped_and_the_answer_kept_with_evidence_lines() -> None:  # EQ-05
    skills = [*_GOOD["required_skills"], {"name": " "}]
    port = _Scripted(_GOOD | {"required_skills": skills})
    model = _extract(port)
    assert len(port.requests) == 1 and [s.name for s in model.required_skills] == ["Go", "Rust"]
    assert "- Experience with Go, Rust or Zig" in model.requirements  # evidence_lines filled the dropped line


def test_an_invalid_answer_is_retried_once_with_the_same_prompt_at_temperature_03() -> None:  # EQ-05
    port = _Scripted({"required_skills": "none"}, _GOOD)
    _extract(port)
    first, second = port.requests
    assert (first.temperature, second.temperature) == (None, 0.3) and first.messages == second.messages
    assert second.seed is not None and second.request_id != first.request_id


def test_invalid_twice_is_extraction_invalid() -> None:  # EQ-05
    twice = _Scripted({"required_skills": "none"}, {})
    with pytest.raises(ExtractionInvalid) as error:
        _extract(twice)
    assert (error.value.code, len(twice.requests)) == ("empty", 2)
