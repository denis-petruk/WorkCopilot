"""What a model's reading may and may not put in the profile (synthetic)."""

import pytest

from job_automation.candidate.domain.extraction import (
    checked_extraction,
    map_extracted_resume,
    position_location,
    stated_lines,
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


def test_only_explicitly_planned_entries_are_dropped_not_completed_study_named_ones() -> None:
    source = """Experience
Data Developer — Harbor Mills | 2022 – Present
Projects
Tide Board (in progress)
- Charted harbor tides.
Planned Portfolio Development (Not Yet Verified)
Harbor Search — retrieval over harbor logs
Education
North Lake College
CPD
Machine Learning Foundations — Example Institute (2023)
Study Skills Certificate — Example Institute (2022)
Current study: Stream processing
"""
    credentials = ("Machine Learning Foundations", "Study Skills Certificate", "Stream processing")
    result = _checked(
        source,
        experience=[_DATA],
        projects=[{"name": "Tide Board"}, {"name": "Harbor Search — retrieval over harbor logs"}],
        credentials=[{"name": name} for name in credentials],
    )
    assert _names(result) == ["Tide Board"]
    assert [c.name for c in result.credentials or []] == list(credentials[:2])


def test_a_bulleted_planned_label_drops_its_items_but_not_the_next_bullet() -> None:
    source = """Experience
Data Developer — Harbor Mills | 2022 – Present
Skills
• Languages: Python, SQL
• RAG — planned portfolio: Harbor Oracle, Tide Index
• Data: Dock Ledger
Projects
Tide Board
• Planned development of a tide API with harbor partners.
"""
    projects = [{"name": "Tide Board"}, {"name": "Harbor Oracle"}, {"name": "Dock Ledger"}]
    result = _checked(source, experience=[_DATA], projects=projects, credentials=[{"name": "Tide Index"}])

    assert _names(result) == ["Tide Board", "Dock Ledger"] and result.credentials == []
    verified = stated_lines(source)  # a sentence that starts with "Planned" is not a label
    assert "• Planned development of a tide API with harbor partners." in verified
    assert not any("Harbor Oracle" in line for line in verified)


def test_planned_and_study_skills_are_never_the_owners_skills() -> None:
    source = (
        "Pat Doe\nTECHNICAL SKILLS\nLanguages: Python, SQL\n\nEXPERIENCE\nAcme Corp — Developer (2023 – Present)\n"
        "- Built backend services with Python and SQL.\n\nPlanned Portfolio Development (Not Yet Verified)\n"
        "- Build RAG service using vector retrieval in Python.\nCurrent study: GraphRAG\n"
    )
    role = {"company": "Acme Corp", "title": "Developer", "skills": ["Python", "SQL", "RAG"]}
    checked = _checked(source, experience=[role], projects=[{"name": "Planned Portfolio Development"}],
                       skills=[{"name": name} for name in ("Python", "RAG", "GraphRAG")])  # fmt: skip
    candidate = map_extracted_resume(checked)
    assert {skill.name for skill in candidate.skills} == {"Python", "SQL"} and not candidate.projects


@pytest.mark.parametrize(
    ("raw", "stored"),
    [
        ("Toronto, ON", Location(city="Toronto", region="ON")),
        ("Toronto, Ontario, Canada", Location(city="Toronto", region="Ontario", country="Canada")),
        ("Toronto, ON, Canada (Hybrid)", Location(city="Toronto", region="ON", country="Canada")),
        ("Remote", "remote"),
        ("Remote sensing lab", Location(city="Remote sensing lab")),
        (None, None),
    ],
)
def test_a_position_location_is_read_as_written(raw: str | None, stored: object) -> None:
    assert position_location(raw) == stored


def test_a_project_keeps_its_skills_as_its_tool_line() -> None:
    source = "PROJECTS\nQueryBridge\nPython, FastAPI\n"
    checked = _checked(source, projects=[{"name": "QueryBridge", "skills": ["Python", "FastAPI", "Rust"]}])
    assert map_extracted_resume(checked).projects[0].tech_stack == "Python, FastAPI"
