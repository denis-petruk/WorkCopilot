"""What a model's reading may and may not put in the profile (synthetic)."""

import pytest

from job_automation.candidate.domain.extraction import (
    checked_extraction,
    map_extracted_resume,
    position_location,
)
from job_automation.candidate.domain.intake import ExtractedResume
from job_automation.candidate.domain.models import Location


def _checked(source: str, **sections: object) -> ExtractedResume:
    """What is left of the model's answer once it is checked against the source."""
    payload = ExtractedResume.model_validate(sections)
    return checked_extraction(payload, source_text=source)


def _role(title: str, company: str, start: str | None = None, end: str | None = None) -> dict[str, object]:
    dates = {"start_date": start, "end_date": end} if start else {}
    return {"title": title, "company": company, **dates}


def _roles(result: ExtractedResume) -> list[tuple[str, str, str | None, str | None]]:
    return [(r.title, r.company, r.start_date, r.end_date) for r in result.experience or []]


def _projects(result: ExtractedResume) -> list[tuple[str, str | None, list[str] | None]]:
    return [(p.name, p.description, p.highlights) for p in result.projects or []]


def _names(result: ExtractedResume) -> list[str]:
    return [p.name for p in result.projects or []]


_DATA = _role("Data Developer", "Harbor Mills")


def test_ambiguous_or_redacted_evidence_fills_nothing() -> None:
    repeated = """Experience
Developer, Coast Labs, 2019 to 2020
- Built tools.
Developer, Coast Labs, 2022 to 2023
- Shipped updates."""
    roles = _checked(repeated, experience=[_role("Developer", "Coast Labs")]).experience
    assert roles and roles[0].start_date is None and not roles[0].highlights

    names = ("Data Fundamentals", "Lab Tools", "Intro Workshop")
    awards = """Professional Certifications
Data Fundamentals - Example Institute, 2020
Lab Tools - Example Institute, 2019
Lab Tools - Example Institute, 2021
Intro Workshop - Example Institute, expected 2027"""
    credentials = _checked(awards, credentials=[{"name": n, "issuer": "Example Institute"} for n in names]).credentials
    assert [c.date for c in credentials or []] == [None, None, None]

    redacted = _role("Developer", "[REDACTED_CONTACT]")
    result = _checked("Developer\nSkills\nPython", experience=[redacted], skills=[{"name": "Python"}])
    assert not result.experience and [s.name for s in result.skills or []] == ["Python"]


@pytest.mark.parametrize(
    ("raw", "stored"),
    [
        ("Toronto, ON", Location(city="Toronto", region="ON")),
        ("Toronto, Ontario, Canada", Location(city="Toronto", region="Ontario", country="Canada")),
        ("Toronto, ON, Canada (Hybrid)", Location(city="Toronto", region="ON", country="Canada")),
        ("Remote", "remote"),
        ("Remote sensing lab", Location(city="Remote sensing lab")),
        (None, None),
        ("2024 – 2025 | Early-stage startup", None),
        ("2021 - Present", None),
        ("Hamilton, Ontario | 2025 – Present", Location(city="Hamilton", region="Ontario")),
        ("2021 to 2022 | Remote", "remote"),
    ],
)
def test_a_position_location_is_read_as_written(raw: str | None, stored: object) -> None:
    assert position_location(raw) == stored


def test_an_activity_with_a_place_and_dates_for_a_title_is_shown_but_is_no_job() -> None:
    entries = [_role("Toronto, ON | 2022 – 2024", "Harbor Student Club") | {"highlights": ["Ran 3 workshops"]}, _DATA]
    profile = map_extracted_resume(ExtractedResume.model_validate({"experience": entries}))
    assert [job.company for job in profile.employment] == ["Harbor Mills"]
    assert [(p.name, p.description, p.highlights) for p in profile.projects] == [
        ("Harbor Student Club", "Toronto, ON | 2022 – 2024", ["Ran 3 workshops"])
    ]


def test_a_project_keeps_its_skills_as_its_tool_line() -> None:
    source = "PROJECTS\nQueryBridge\nPython, FastAPI\n"
    checked = _checked(source, projects=[{"name": "QueryBridge", "skills": ["Python", "FastAPI", "Rust"]}])
    assert map_extracted_resume(checked).projects[0].tech_stack == "Python, FastAPI"
