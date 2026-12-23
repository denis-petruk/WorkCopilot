"""Nothing stated is lost to one bad value, a short answer, or a model that lists skill categories (synthetic)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from pydantic import BaseModel

from job_automation.candidate.domain.grounding import stated_lines
from job_automation.candidate.domain.intake import ExtractedResume, without_invalid
from job_automation.infrastructure.llm.resume_parser import LLMResumeParser
from job_automation.shared.llm import LLMRequest, LLMResult, LLMSchemaError, UsageSnapshot

_SOURCE = """Professional experience
Data Developer — Harbor Mills
2022 – Present
- Built ingestion jobs.
Projects
Tide Board — harbor tide charts
2026 – Present · [URL_1]
- Charted harbor tides from gauge feeds.
Quarry Map
2024
- Mapped survey points for the field crew.
Dock Ledger
2021 – 2023
- Tracked berth bookings in a web app.
Education
North Lake College — Diploma, 2018
Technical skills
• Cloud & DevOps: Docker, Git, automated
CI/CD, infrastructure (AWS, Azure).
• Programming languages: Python, C#, SQL.
Languages: Go, .NET MAUI
• RAG — planned portfolio development: pgvector, reranking.
Languages: English (native), French
"""
_PROJECTS: list[dict[str, Any]] = [
    {"name": "Tide Board", "links": [{"type": "url", "url": "[URL_1]"}]},
    {"name": "Quarry Map"},
    {"name": "Dock Ledger"},
]


class _OneProjectAtATime:
    """Answers a part with only its first project, as the live model did."""

    def __init__(self, *, fail_followups: bool = False) -> None:
        self.asked: list[str] = []
        self.fail_followups = fail_followups

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        text = request.messages[-1].content
        fields = schema.model_json_schema()["properties"]
        payload: dict[str, object] = {"complete": True}
        if "projects" in fields:
            if self.fail_followups and self.asked and any("Tide Board" in a for a in self.asked):
                raise LLMSchemaError("broken")
            payload["projects"] = [p for p in _PROJECTS if p["name"] in text][:1]
        elif "experience" in fields:
            payload["experience"] = [{"company": "Harbor Mills", "title": "Data Developer"}]
        else:
            payload["education"] = [{"institution": "North Lake College"}]
        self.asked.append(text)
        usage = UsageSnapshot(calls=1, prompt_tokens=100, completion_tokens=50)
        return LLMResult(
            request_id=request.request_id, parsed=schema.model_validate(payload), model_name="x", usage=usage
        )


def test_entries_an_answer_leaves_out_are_asked_for_one_at_a_time_and_joined() -> None:
    port = _OneProjectAtATime()
    read = asyncio.run(LLMResumeParser(port).extract(_SOURCE))
    assert [p.name for p in read.projects or []] == ["Tide Board", "Quarry Map", "Dock Ledger"]
    again = [text for text in port.asked if "Quarry Map" in text and "Tide Board" not in text]
    assert len(again) == 1 and "Dock Ledger" not in again[0]
    assert read.projects and read.projects[0].links and read.projects[0].links[0].url == "[URL_1]"  # not stripped


def test_a_failed_second_request_keeps_what_was_read() -> None:
    read = asyncio.run(LLMResumeParser(_OneProjectAtATime(fail_followups=True)).extract(_SOURCE))
    assert [p.name for p in read.projects or []] == ["Tide Board"] and read.education


def test_category_skill_lines_are_read_by_code_and_not_sent() -> None:
    port = _OneProjectAtATime()
    read = asyncio.run(LLMResumeParser(port).extract(_SOURCE))
    assert [(s.name, s.source_category) for s in read.skills or []] == [
        ("Docker", "Cloud & DevOps"), ("Git", "Cloud & DevOps"), ("automated CI/CD", "Cloud & DevOps"),
        ("infrastructure (AWS, Azure)", "Cloud & DevOps"), ("Python", "Programming languages"),
        ("C#", "Programming languages"), ("SQL", "Programming languages"), ("Go", "Languages"),
        (".NET MAUI", "Languages"),
    ]  # fmt: skip
    sent = "\n".join(port.asked)
    assert "Docker" not in sent and "Languages: English (native), French" in sent  # spoken languages stay


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("links", [{"type": "url", "url": ""}]),
        ("skills", [{"name": ""}, {"name": "SQL", "source_category": 4}]),
        ("languages", [{"name": "French", "proficiency": ["x"]}]),
        ("credentials", [{"name": "Crane Ticket", "date": 2024}]),
        ("education", [{"institution": "North Lake College", "end_date_status": "soon", "coursework": "maths"}]),
        ("projects", [{"name": "Tide Board", "description": {}, "highlights": [None, "Charted."], "extra": 1}]),
        ("interests", "sailing"),
        ("professional_summary", 7),
    ],
)
def test_a_bad_value_costs_only_itself(field: str, value: object) -> None:
    role = {"company": "Harbor Mills", "title": "Data Developer", "location": 3}
    read = without_invalid({"experience": [role, {"company": "No Title"}], field: value})
    assert isinstance(read, ExtractedResume)
    assert read.experience and [(r.company, r.location) for r in read.experience] == [("Harbor Mills", None)]


@pytest.mark.parametrize(
    "line",
    [
        "• Vector search, reranking — current study and a planned production portfolio project.",
        "• Stream processing; no completed hands-on streaming implementation claimed.",
        "- Container orchestration (currently learning)",
    ],
)
def test_a_line_that_says_the_work_is_not_done_supports_no_skill(line: str) -> None:
    done = "- Planned and delivered the berth booking migration; no completed booking was lost."
    assert stated_lines(f"{done}\n{line}\n") == [done]
