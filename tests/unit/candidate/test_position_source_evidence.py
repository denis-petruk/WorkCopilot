"""Regression cases from local intake applied to synthetic résumé excerpts."""

import pytest

from job_automation.candidate.domain.extraction import (
    partition_planned_lines,
    project_tech_stacks,
    validate_and_normalize_extraction,
)
from job_automation.candidate.domain.intake import ExtractedResume
from job_automation.candidate.domain.role_evidence import anchored_role_evidence


def _checked(source: str, **sections: object) -> ExtractedResume:
    """What is left of the model's answer once it is checked against the source."""
    payload = ExtractedResume.model_validate(sections)
    return validate_and_normalize_extraction(payload, source_text=source).payload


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


def test_heading_and_attached_bullets_repair_incomplete_output_without_inventing_terms() -> None:
    source = """Alex Example
Experience
Developer, Coast Labs, 2021-01 to 2022-05
- Built weather APIs.
Lead, Coast Labs, 2022-06 to Present
- Coached engineers.
Projects
Rain Gauge - Local weather archive
Technologies: Python, SQL"""
    stated = [
        {**_role("Developer", "Coast Labs"), "employment_type": "Full-time"},
        {**_role("Lead", "Coast Labs"), "employment_type": "Reasoning: not in the source text."},
    ]
    result = _checked(source, experience=stated)
    assert [(r.start_date, r.end_date, r.highlights, r.employment_type) for r in result.experience or []] == [
        ("2021-01", "2022-05", ["Built weather APIs."], None),
        ("2022-06", "Present", ["Coached engineers."], None),
    ]
    assert project_tech_stacks(source)["rain gauge"] == "Python, SQL"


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
    assert [c.date for c in credentials or []] == ["2020", None, None]

    redacted = _role("Developer", "[REDACTED_CONTACT]")
    result = _checked("Developer\nSkills\nPython", experience=[redacted], skills=[{"name": "Python"}])
    assert not result.experience and [s.name for s in result.skills or []] == ["Python"]


def test_role_dates_following_multiline_headings_do_not_leak_across_entries() -> None:
    source = """Professional Experience
Developer — Coast Labs (contract)
Toronto, Canada | 2021 – 2022
Lead — Coast Labs
2023 – Present | On-site
Technical Leadership
Maintainer
Valley Software
Canada | 2020 – 2021
Education
Example College
2015 to 2019
"""
    stated = [_role("Developer", "Coast Labs"), _role("Lead", "Coast Labs"), _role("Maintainer", "Valley Software")]
    assert _roles(_checked(source, experience=stated)) == [  # the last title and company are on two lines
        ("Developer", "Coast Labs", "2021", "2022"), ("Lead", "Coast Labs", "2023", "Present"),
        ("Maintainer", "Valley Software", "2020", "2021"),
    ]  # fmt: skip


# Leadership and community entries are projects, never roles (owner decision, resume-extraction-v14).
def test_leadership_headings_duties_and_echoes_are_never_roles() -> None:
    heading = "Technical Leadership & Community Involvement"
    source = f"""Professional Experience
Coast Labs — Platform Developer, Backend Systems (Contract)
Toronto, Canada | 2021 – 2022
{heading}
Maintainer — Valley Software
Toronto, Canada | 2020 – 2021
Program Mentor — Lantern Club | 2021 – Present
Contributions
Documented a workshop recipe and prepared a short note on the alternatives
so the workshop team could discuss.
- Shared notes — revised in 2024
Education
Example College
"""
    result = _checked(source, experience=[
        _role("Platform Developer, Backend Systems", "Coast Labs"),
        _role("Maintainer", "Valley Software"),
        _role("Program Mentor", "Lantern Club", "2021", "Present"),
        _role(heading, "Valley Software"),
        _role("Maintainer", heading),
    ])  # fmt: skip
    assert _roles(result) == [("Platform Developer, Backend Systems", "Coast Labs", "2021", "2022")]
    assert [p[:2] for p in _projects(result)] == [
        ("Maintainer", "Valley Software · Toronto, Canada · 2020 – 2021"),
        ("Program Mentor", "Lantern Club · 2021 – Present"),
    ]


def test_leadership_recovers_distinct_dated_stints_without_replacing_model_history() -> None:
    source = """Experience
Library Helper, Local Library
- Catalogued.
Technical Leadership
Volunteer Coordinator — Garden Club (2016 – 2018)
- Organized volunteer signups.
Volunteer Coordinator — Garden Club
North Town | 2021 – 2023
- Scheduled the garden crew.
Library Helper
Planned Portfolio (Not Yet Verified)
Program Mentor — Another Club | 2024 – Present
"""
    result = _checked(source, experience=[{**_role("Library Helper", "Local Library"), "highlights": ["Catalogued."]}])

    assert [(r.title, r.start_date, r.highlights) for r in result.experience or []] == [
        ("Library Helper", None, ["Catalogued."])
    ]
    assert _projects(result) == [
        ("Volunteer Coordinator", "Garden Club · 2016 – 2018", ["Organized volunteer signups."]),
        ("Volunteer Coordinator", "Garden Club · North Town · 2021 – 2023", ["Scheduled the garden crew."]),
    ]


def test_leadership_entry_returned_with_a_subtitle_is_not_duplicated() -> None:
    source = """Experience
Data Developer — Harbor Mills | 2022 – Present
Technical Leadership & Community Involvement
Workshop Mentor — Lakeview Code Club
Lakeview, ON | 2023 – Present
- Ran monthly sessions.
"""
    subtitled = {"name": "Workshop Mentor — Lakeview Code Club", "highlights": ["Ran monthly sessions."]}
    result = _checked(source, experience=[_DATA], projects=[subtitled])
    assert _projects(result) == [("Workshop Mentor", "Lakeview Code Club", ["Ran monthly sessions."])]


# PDF-shaped text: bullet glyphs stripped, body lines wrapped, a one-part leadership heading.
_UNMARKED = """Experience
Data Developer — Harbor Mills
Lakeview, ON | 2022 – Present
Skills
RAG — planned portfolio: Harbor Oracle
Projects
Tide Board
Charted harbor tides from public gauge feeds, reconciled
rows, and flagged unverified totals before review.
Dock Ledger
Tracked berth bookings in a small web app.
Technical Leadership & Community Involvement
Circle Facilitator
Riverton, ON | 2022 – Present
Hosted fortnightly study circles for new analysts and
paired them with reviewers.
Education
North Lake College
"""


@pytest.mark.parametrize("returned", [[], [{"name": "Circle Facilitator"}]])
def test_a_one_part_leadership_heading_is_one_project_never_a_role(returned: list[dict[str, str]]) -> None:
    projects = [{"name": "Tide Board"}, {"name": "Dock Ledger"}, {"name": "Harbor Oracle"}, *returned]
    result = _checked(_UNMARKED, experience=[_DATA], projects=projects)

    # a wrapped line mentioning "unverified" does not drop the project after it
    assert sorted(_names(result)) == ["Circle Facilitator", "Dock Ledger", "Tide Board"]
    assert [r[0] for r in _roles(result)] == ["Data Developer"]
    assert "Circle Facilitator" not in [r.title for r in anchored_role_evidence(_UNMARKED)]
    if not returned:
        assert ("Circle Facilitator", "Riverton, ON · 2022 – Present") in [p[:2] for p in _projects(result)]
    verified, planned = partition_planned_lines(_UNMARKED, explicit_only=True)
    assert "Dock Ledger" in verified and planned == ("RAG — planned portfolio: Harbor Oracle",)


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
    for explicit_only in (True, False):  # a sentence that starts with "Planned" is not a label
        verified, planned = partition_planned_lines(source, explicit_only=explicit_only)
        assert "• Planned development of a tide API with harbor partners." in verified
        assert planned == ("• RAG — planned portfolio: Harbor Oracle, Tide Index",)
