"""Sectioned intake must count positions, not section mentions or employers."""

from __future__ import annotations

import asyncio

import pytest
from pydantic import BaseModel

from job_automation.candidate.domain.extraction import validate_and_normalize_extraction
from job_automation.infrastructure.llm.budget import output_budget, prompt_token_estimate
from job_automation.infrastructure.llm.resume_parser import RESUME_EXTRACTION_VERSION, LLMResumeParser
from job_automation.shared.llm import (
    LLMContextOverflow,
    LLMMessage,
    LLMRequest,
    LLMResult,
    LLMSchemaError,
    LLMTimeout,
    UsageSnapshot,
)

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
    def __init__(
        self, *, failures: frozenset[int] = frozenset(), error: type[Exception] = LLMSchemaError
    ) -> None:
        self.calls: list[LLMRequest] = []
        self.failures = failures
        self.error = error

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        self.calls.append(request)
        if len(self.calls) in self.failures:
            raise self.error("invalid response")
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
    assert len(port.calls) <= 5  # the global budget (_MAX_CALLS)


_NO_PROJECTS = _SOURCE[: _SOURCE.index("Projects\n", _SOURCE.index("Valley Library"))].replace(
    "Selected Projects\nRain Gauge\n", ""
) + "Education\nNorth Lake College\nSkills\nPython, SQL\n"
_DESCRIPTIVE = _SOURCE.replace("Selected Projects\nRain Gauge\n", "").replace(
    "\nProjects\n", "\nSoftware Engineering & Data Projects\n"
)


@pytest.mark.parametrize(
    ("source", "calls", "roles", "projects"),
    [
        ("Alex Example\nDeveloper, Coast Labs\nRain Gauge", 1, 1, 1),  # unstructured: one pass, nothing merged
        (_DESCRIPTIVE, 3, 3, 3),
        (_NO_PROJECTS, 2, 3, 0),
    ],
)
def test_the_headings_decide_how_many_calls_are_made(source: str, calls: int, roles: int, projects: int) -> None:
    port = _Sections()
    result = asyncio.run(LLMResumeParser(port).extract(source))
    assert len(port.calls) == calls
    assert len(result.experience or []) == roles and len(result.projects or []) == projects


def _four_sections() -> str:
    technical = "Programming Languages: Python, SQL\nUnique tools: " + ", ".join(f"Tech{i}" for i in range(500))
    return _SOURCE.replace("Python, SQL", technical)


def test_large_dedicated_skills_section_is_isolated_with_four_calls() -> None:
    port = _Sections()
    asyncio.run(LLMResumeParser(port).extract(_four_sections()))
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


# FLS-01: invented names only, in the shape of a full master résumé.
_MASTER_SHAPE = """Jordan Sample
jordan@example.invalid
Summary
Backend developer who builds small data tools.
Skills
Languages: Python, SQL
Planned learning: GraphRAG, vector search
Experience
Data Developer — Harbor Mills
Lakeview, ON | 2022 – Present
- Built ingestion jobs.
Junior Developer — Harbor Mills
Lakeview, ON | 2020 – 2022
- Wrote report scripts.
Support Analyst — Pine Clinic
Rivertown, ON | 2018 – 2020
- Triaged data tickets.
Projects
Trail Notes — Offline field journal
- Synced notes without a network.
Tide Board
- Charted harbor tides.
Quarry Map
- Mapped survey points.
Technical Leadership & Community Involvement
Workshop Mentor — Lakeview Code Club
Lakeview, ON | 2023 – Present
- Ran monthly sessions built around Trail Notes.
Education
North Lake College
Diploma, Computer Programming (2016 – 2018)
East Valley Institute
Certificate, Data Analysis (2015 – 2016)
CPD
Cloud Basics Certificate — Sky Academy (2023)
Current study: Stream processing
"""
_JOBS = {
    "Data Developer — Harbor Mills": {"title": "Data Developer", "company": "Harbor Mills", "start_date": "2022",
                                      "end_date": "Present", "highlights": ["Built ingestion jobs."]},
    "Junior Developer — Harbor Mills": {"title": "Junior Developer", "company": "Harbor Mills", "start_date": "2020",
                                        "end_date": "2022", "highlights": ["Wrote report scripts."]},
    "Support Analyst — Pine Clinic": {"title": "Support Analyst", "company": "Pine Clinic", "start_date": "2018",
                                      "end_date": "2020", "highlights": ["Triaged data tickets."]},
}
_PROJECT_ROWS: dict[str, list[dict[str, object]]] = {
    # The cross-referenced project comes back twice: plain, and as an em-dash subtitle variant.
    "Trail Notes": [{"name": "Trail Notes", "highlights": ["Synced notes without a network."]},
                    {"name": "Trail Notes — Offline field journal"}],
    "Tide Board": [{"name": "Tide Board", "highlights": ["Charted harbor tides."]}],
    "Quarry Map": [{"name": "Quarry Map", "highlights": ["Mapped survey points."]}],
    "Workshop Mentor": [{"name": "Workshop Mentor", "description": "Lakeview Code Club, Lakeview, ON (2023 – Present)",
                         "highlights": ["Ran monthly sessions built around Trail Notes."]}],
    "Planned learning": [{"name": "GraphRAG", "description": "Planned learning"}],
}
_PROFILE_ROWS: dict[str, dict[str, object]] = {
    "Jordan Sample": {"first_name": "Jordan", "last_name": "Sample"},
    "North Lake College": {"education": [{
        "institution": "North Lake College", "credential": "Diploma", "program": "Computer Programming",
        "start_date": "2016", "end_date": "2018",
    }]},
    "East Valley Institute": {"education": [{
        "institution": "East Valley Institute", "credential": "Certificate", "program": "Data Analysis",
        "start_date": "2015", "end_date": "2016",
    }]},
    "Cloud Basics Certificate": {"credentials": [{"name": "Cloud Basics Certificate", "issuer": "Sky Academy"}]},
    "Current study": {"credentials": [{"name": "Stream processing"}]},
    "Languages: Python": {"skills": [{"name": "Python"}, {"name": "SQL"}, {"name": "GraphRAG"}]},
}


class _MasterShape:
    """Answers from each chunk's own lines, as a faithful but over-eager model would."""

    def __init__(self) -> None:
        self.chunks: dict[str, list[str]] = {"experience": [], "projects": [], "profile": []}

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        chunk = request.messages[-1].content
        fields = schema.model_json_schema()["properties"]
        payload: dict[str, object] = {"complete": True}
        if "experience" in fields:
            self.chunks["experience"].append(chunk)
            payload["experience"] = [row for header, row in _JOBS.items() if header in chunk]
        elif "projects" in fields:
            self.chunks["projects"].append(chunk)
            payload["projects"] = [row for key, rows in _PROJECT_ROWS.items() if key in chunk for row in rows]
        else:
            self.chunks["profile"].append(chunk)
            for key, part in _PROFILE_ROWS.items():
                if key in chunk:
                    for field, value in part.items():
                        prior = payload.get(field)
                        if isinstance(prior, list) and isinstance(value, list):
                            payload[field] = [*prior, *value]
                        else:
                            payload[field] = value
        return LLMResult(
            request_id=request.request_id,
            parsed=schema.model_validate(payload),
            model_name="synthetic",
            usage=UsageSnapshot(calls=1, prompt_tokens=100, completion_tokens=100),
        )


def test_master_shape_gives_one_row_per_entry_with_leadership_as_a_project() -> None:  # FLS-01, FLS-04
    port = _MasterShape()
    extracted = asyncio.run(LLMResumeParser(port).extract(_MASTER_SHAPE))
    result = validate_and_normalize_extraction(extracted, source_text=_MASTER_SHAPE).payload

    assert RESUME_EXTRACTION_VERSION == "resume-extraction-v14"
    assert sum(map(len, port.chunks.values())) <= 4
    assert any("Workshop Mentor" in chunk for chunk in port.chunks["projects"])
    assert not any("Workshop Mentor" in chunk for chunk in port.chunks["experience"])
    assert result.experience is not None
    assert [(r.title, r.company, r.start_date, r.end_date) for r in result.experience] == [
        ("Data Developer", "Harbor Mills", "2022", "Present"),
        ("Junior Developer", "Harbor Mills", "2020", "2022"),
        ("Support Analyst", "Pine Clinic", "2018", "2020"),
    ]
    assert result.projects is not None
    assert [p.name for p in result.projects] == ["Trail Notes", "Tide Board", "Quarry Map", "Workshop Mentor"]
    assert result.projects[0].description == "Offline field journal"
    assert result.projects[0].highlights == ["Synced notes without a network."]
    assert result.education is not None and len(result.education) == 2
    assert result.credentials is not None
    assert [c.name for c in result.credentials] == ["Cloud Basics Certificate"]
    leaked = {"graphrag", "stream processing"}
    names = [p.name for p in result.projects] + [c.name for c in result.credentials]
    names += [s.name for s in result.skills or []]
    assert not leaked & {name.casefold() for name in names}


# Four sections in order: profile (1), skills (2), experience (3), projects (4).
@pytest.mark.parametrize("error", [LLMTimeout, LLMSchemaError])
def test_failed_experience_gets_one_halved_retry_and_keeps_model_roles(error: type[Exception]) -> None:  # S44E-06
    port = _Sections(failures=frozenset({3}), error=error)
    result = asyncio.run(LLMResumeParser(port).extract(_four_sections()))
    assert len(port.calls) == 5
    assert port.calls[3].max_tokens == port.calls[2].max_tokens // 2
    assert "Coached engineers" in port.calls[3].messages[-1].content
    assert not result.role_evidence_only
    assert result.experience and len(result.experience) == 3


def test_failed_experience_retry_without_role_evidence_still_raises() -> None:  # S44E-06
    # `_SOURCE` has no anchored role lines, so the fallback has nothing to return and the error stands as before;
    # the grounded fallback itself is covered by test_partial_role_intake.
    port = _Sections(failures=frozenset({3, 4}))
    with pytest.raises(LLMSchemaError):
        asyncio.run(LLMResumeParser(port).extract(_four_sections()))
    assert len(port.calls) == 4


def test_failure_outside_experience_gets_no_extra_call_on_four_sections() -> None:
    port = _Sections(failures=frozenset({1}))
    with pytest.raises(LLMSchemaError):
        asyncio.run(LLMResumeParser(port).extract(_four_sections()))
    assert len(port.calls) == 1


_CV_TEXT = ("Built synthetic résumé index tooling for offline tests; documented intake evidence. " * 200)[:16_000]


def _budget(content: str, context_limit: int) -> int:
    messages = (LLMMessage(role="user", content=content),)
    return output_budget(
        messages, max_tokens=8192, context_limit=context_limit, overhead_tokens=512, minimum_tokens=512, code="resume"
    )


@pytest.mark.parametrize(
    ("content", "context_limit", "expected"),
    [
        (_CV_TEXT, 16_384, 8192),  # a 16k-character prompt keeps the whole output budget
        # 30,000 chars estimate to 8,573 prompt tokens; 12,000 - 8,573 - 512 leaves 2,915 for output.
        ("x" * 30_000, 12_000, 2_915),
    ],
)
def test_output_budget(content: str, context_limit: int, expected: int) -> None:
    assert len(_CV_TEXT) == 16_000
    assert _budget(content, context_limit) == expected


def test_estimate_within_1_35x_of_realistic_range() -> None:
    assert prompt_token_estimate((LLMMessage(role="user", content=_CV_TEXT),)) <= 1.35 * (16_000 / 4.0)


def test_output_budget_fails_closed_below_minimum() -> None:
    with pytest.raises(LLMContextOverflow, match="context_budget_insufficient"):
        _budget("x" * 60_000, 16_384)
