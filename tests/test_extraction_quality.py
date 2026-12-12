"""Stage 16 extraction quality: salvage, retry, evidence lines, any-of groups, section skills."""

from __future__ import annotations

import asyncio
import json

import pytest
from pydantic import BaseModel

from job_automation.candidate.extraction import section_skills, validate_and_normalize_extraction
from job_automation.candidate.intake_contracts import ExtractedResume
from job_automation.config import AppSettings
from job_automation.infrastructure.llm.job_inference import JOB_MODEL_VERSION, LLMJobModelExtractor, chunk_jd
from job_automation.infrastructure.llm.ollama import OllamaLLMAdapter
from job_automation.jobs.pipeline import JobChunks, JobModel, SkillReq, evidence_lines, model_requirements
from job_automation.shared.errors import ExtractionInvalid
from job_automation.shared.ids import RequestId
from job_automation.shared.llm import (
    LLMPriority,
    LLMRequest,
    LLMResult,
    LLMSchemaError,
    UsageSnapshot,
    salvage,
)


class _Item(BaseModel):
    name: str
    year: int | None = None


class _Doc(BaseModel):
    title: str
    items: list[_Item] = []
    tags: list[str] = []


def test_salvage_drops_only_the_invalid_field() -> None:  # EQ-05
    doc = salvage(_Doc, {"title": "t", "items": [{"name": "a", "year": "x"}, {"name": "b"}]})
    assert doc is not None and [(i.name, i.year) for i in doc.items] == [("a", None), ("b", None)]


def test_salvage_drops_only_the_invalid_item() -> None:  # EQ-05
    items = [{"name": "a"}, {"year": 3}, {"name": "c"}, {"name": 7}]
    doc = salvage(_Doc, {"title": "t", "items": items, "tags": [1, "x"]})
    assert doc is not None and [i.name for i in doc.items] == ["a", "c"] and doc.tags == ["x"]


def test_salvage_returns_none_when_the_root_is_unusable() -> None:  # EQ-05
    assert salvage(_Doc, {"items": []}) is None and salvage(_Doc, ["nope"]) is None
    data = {"title": "t", "items": [{"name": 1}]}
    salvage(_Doc, data)
    assert data == {"title": "t", "items": [{"name": 1}]}  # the caller's data is never mutated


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
    assert JOB_MODEL_VERSION == "job-model-extract-v6" and "list every name" in system.content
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


def test_section_skills_split_compounds_and_take_the_category_from_the_label() -> None:  # EQ-03
    text = (
        "Pat Doe\nTechnical Skills\nLanguages: Python; Go, SQL and NoSQL\n"
        "Tools: Git/GitHub, HTML/CSS, CI/CD, UI/UX, Docker (Compose, v2), Python (5 years)\nExperience\nAcme, Dev\n"
    )
    got = dict(section_skills(text))
    assert list(got) == [
        "Python", "Go", "SQL", "NoSQL", "Git", "GitHub", "HTML", "CSS", "CI/CD", "UI/UX", "Docker", "Compose",
    ]  # fmt: skip
    assert got["Go"] == "Languages" and got["GitHub"] == "Tools" and "v2" not in "".join(got)


def test_section_skills_layouts_and_no_leak_past_the_section() -> None:  # EQ-03
    assert section_skills("Skills: Python, Rust\nEmail: x@y\nSummary, with comma") == (
        ("Python", "Skills"), ("Rust", "Skills")
    )
    assert section_skills("Skills\nPython, Go\n- Rust\nEducation\nBSc, Uni") == (
        ("Python", "Skills"), ("Go", "Skills"), ("Rust", "Skills")
    )
    assert section_skills("No such section\nPython, Go") == ()


def test_missing_section_skills_are_added_without_duplicates() -> None:  # EQ-03
    payload = ExtractedResume.model_validate(
        {"skills": [{"name": "python", "source_category": "Skills"}], "experience": [
            {"company": "Acme", "title": "Dev", "skills": ["Rust"]}]}
    )
    source = "Skills\nPython, Rust, Node.js/Express, Kafka\n"
    got = validate_and_normalize_extraction(payload, source_text=source).payload
    # Rust is also on an entry: the label still gives it a category
    assert [(s.name, s.source_category) for s in got.skills or []] == [
        ("python", "Skills"), ("Rust", "Skills"), ("Node.js", "Skills"), ("Express", "Skills"), ("Kafka", "Skills")
    ]


def test_a_bad_date_keeps_the_entry_and_the_rest_of_the_résumé() -> None:  # EQ-05
    data = {"experience": [{"company": "Acme", "title": "Dev", "start_date": 2019, "skills": ["Go"]}], "skills": []}
    got = salvage(ExtractedResume, data)
    assert got is not None and got.experience is not None
    assert (got.experience[0].title, got.experience[0].start_date, got.experience[0].skills) == ("Dev", None, ["Go"])


def test_headingless_signals() -> None:  # JE-02
    prose = "\n".join(f"We build things for customers number {i} every day." for i in range(200))
    signals = "5+ years of backend work\nMust have Python experience\nKubernetes is a plus"
    chunks = chunk_jd(prose + "\n" + signals, ("Python",))
    assert "5+ years of backend work" in chunks.requirements
    assert "Must have Python experience" in chunks.requirements
    assert "Kubernetes is a plus" in chunks.requirements
    assert len(chunks.unlabeled) <= 1500


def test_headingless_prose() -> None:  # JE-02
    prose = "\n".join(f"We build things for customers number {i} every day." for i in range(200))
    chunks = chunk_jd(prose, ())
    assert chunks.requirements == ""
    assert 0 < len(chunks.unlabeled) <= 1500


def test_headingless_skill_line_survives_the_cap() -> None:  # JE-02
    prose = "\n".join(f"We build things for customers number {i} every day." for i in range(200))
    chunks = chunk_jd(prose + "\nGo, Rust and Terraform on AWS\n", ("Go", "Rust", "Terraform"))
    assert "Go, Rust and Terraform on AWS" in chunks.requirements
