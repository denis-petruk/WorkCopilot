"""Sectioned intake must count positions, not section mentions or employers."""

from __future__ import annotations

import asyncio

import pytest
from pydantic import BaseModel

from job_automation.infrastructure.llm.resume_parser import LLMResumeParser
from job_automation.shared.llm import LLMRequest, LLMResult, LLMSchemaError, LLMTimeout, UsageSnapshot

_SOURCE = """Alex Example
alex@example.invalid
Relevant Experience
Developer, Coast Labs, 2021 to 2022
Selected Projects
Rain Gauge
Experience
Developer, Coast Labs, 2021 to 2022
- Built weather APIs.
Lead, Coast Labs, 2022 to Present
- Coached engineers.
Developer, Valley Library, 2019 to 2020
- Indexed the catalog.
Projects
Rain Gauge
- Charted local weather.
Local Ledger
Night Atlas
Education
North Lake College
Skills
Python, SQL
"""


class _Sections:
    def __init__(self, *, failures: frozenset[int] = frozenset()) -> None:
        self.calls: list[LLMRequest] = []
        self.failures = failures

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        self.calls.append(request)
        if len(self.calls) in self.failures:
            raise LLMSchemaError("invalid response")
        chunk = request.messages[-1].content
        assert "alex@example.invalid" not in chunk
        # A summary can echo a role or project. A repeated heading can also produce
        # two rows in one section, one with details and one without.
        role = {"company": "Coast Labs", "title": "Developer", "start_date": "2021", "end_date": "2022"}
        project = {"name": "Rain Gauge"}
        payload: dict[str, object] = {"complete": True, "experience": [role], "projects": [project]}
        if "Coached engineers" in chunk:
            payload["experience"] = [
                role,
                {**role, "highlights": ["Built weather APIs."]},
                {"company": "Coast Labs", "title": "Lead", "start_date": "2022", "end_date": "Present"},
                {"company": "Valley Library", "title": "Developer", "start_date": "2019", "end_date": "2020"},
            ]
        if "Night Atlas" in chunk:
            payload["projects"] = [project, {**project, "highlights": ["Charted local weather."]},
                                   {"name": "Local Ledger"}, {"name": "Night Atlas"}]
        if "North Lake College" in chunk:
            payload.update(first_name="Alex", education=[{"institution": "North Lake College"}])
        return LLMResult(
            request_id=request.request_id,
            parsed=schema.model_validate(payload),
            model_name="synthetic",
            usage=UsageSnapshot(calls=1, prompt_tokens=100, completion_tokens=100),
        )


def test_repeated_sections_keep_distinct_positions_and_details_without_cross_section_echoes() -> None:
    port = _Sections(failures=frozenset({1}))
    result = asyncio.run(LLMResumeParser(port).extract(_SOURCE))
    assert 2 <= len(port.calls) <= 4
    assert result.first_name == "Alex" and result.education and result.education[0].institution == "North Lake College"
    assert result.experience and [(r.company, r.title) for r in result.experience] == [
        ("Coast Labs", "Developer"), ("Coast Labs", "Lead"), ("Valley Library", "Developer")
    ]
    assert result.experience[0].highlights == ["Built weather APIs."]
    assert result.projects and [p.name for p in result.projects] == ["Rain Gauge", "Local Ledger", "Night Atlas"]
    assert result.projects[0].highlights == ["Charted local weather."]


def test_failure_does_not_commit_partial_sections_or_exceed_global_budget() -> None:
    port = _Sections(failures=frozenset(range(2, 10)))
    with pytest.raises(LLMSchemaError):
        asyncio.run(LLMResumeParser(port, max_retries=5).extract(_SOURCE))
    assert len(port.calls) <= 4


def test_unstructured_document_keeps_one_pass_and_no_global_deduplication() -> None:
    port = _Sections()
    result = asyncio.run(LLMResumeParser(port).extract("Alex Example\nDeveloper, Coast Labs\nRain Gauge"))
    assert len(port.calls) == 1
    assert result.experience and result.projects



def test_descriptive_project_heading_preserves_the_sectioned_path() -> None:
    port = _Sections()
    source = _SOURCE.replace("Selected Projects\nRain Gauge\n", "").replace(
        "\nProjects\n", "\nSoftware Engineering & Data Projects\n",
    )
    result = asyncio.run(LLMResumeParser(port).extract(source))
    assert len(port.calls) == 3
    assert result.projects and len(result.projects) == 3
    assert result.experience and len(result.experience) == 3



def test_explicit_experience_and_education_use_two_calls_without_a_projects_heading() -> None:
    port = _Sections()
    source = """Alex Example
Experience
Developer, Coast Labs, 2021 to 2022
Lead, Coast Labs, 2022 to Present
- Coached engineers.
Developer, Valley Library, 2019 to 2020
Education
North Lake College
Skills
Python, SQL
"""
    result = asyncio.run(LLMResumeParser(port).extract(source))
    assert len(port.calls) == 2
    assert result.experience and len(result.experience) == 3
    assert result.education and result.education[0].institution == "North Lake College"
    assert not result.projects



def test_large_dedicated_skills_section_is_isolated_with_four_calls() -> None:
    port = _Sections()
    technical = "Programming Languages: Python, SQL\nUnique tools: " + ", ".join(f"Tech{i}" for i in range(500))
    candidate = _SOURCE.replace("Python, SQL", technical)
    asyncio.run(LLMResumeParser(port).extract(candidate))
    assert len(port.calls) == 4
    calls_with_tools = [call for call in port.calls if "Unique tools" in call.messages[-1].content]
    assert len(calls_with_tools) == 1 and "North Lake College" not in calls_with_tools[0].messages[-1].content
    assert any("North Lake College" in call.messages[-1].content for call in port.calls)


class _SlowPort:
    async def invoke(self, _request: LLMRequest, _schema: type[BaseModel]) -> LLMResult:
        await asyncio.sleep(1.0)
        raise AssertionError("deadline should have expired")


def test_hard_wall_deadline_raises_without_repeating_inference() -> None:
    port = _SlowPort()
    with pytest.raises(LLMTimeout, match="resume:timeout"):
        asyncio.run(LLMResumeParser(port, timeout_s=0.01).extract(_SOURCE))
