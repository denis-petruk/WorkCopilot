"""Regression cases from local intake applied to synthetic résumé excerpts."""

from job_automation.candidate.domain.extraction import (
    partition_planned_lines,
    project_tech_stacks,
    validate_and_normalize_extraction,
)
from job_automation.candidate.domain.intake import ExtractedResume
from job_automation.candidate.domain.role_evidence import anchored_role_evidence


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
    extracted = ExtractedResume.model_validate({"experience": [
        {"company": "Coast Labs", "title": "Developer", "employment_type": "Full-time"},
        {"company": "Coast Labs", "title": "Lead", "employment_type": "Reasoning: not in the source text."},
    ]})
    normalized = validate_and_normalize_extraction(extracted, source_text=source)
    assert normalized.payload.experience
    developer, lead = normalized.payload.experience
    assert (developer.start_date, developer.end_date) == ("2021-01", "2022-05")
    assert (lead.start_date, lead.end_date) == ("2022-06", "Present")
    assert developer.highlights == ["Built weather APIs."]
    assert lead.highlights == ["Coached engineers."]
    assert developer.employment_type is None and lead.employment_type is None
    assert "Reasoning:" not in str(normalized.notices)
    assert project_tech_stacks(source)["rain gauge"] == "Python, SQL"


def test_repeated_titles_do_not_inherit_dates_or_bullets_from_an_ambiguous_stint() -> None:
    source = """Experience
Developer, Coast Labs, 2019 to 2020
- Built tools.
Developer, Coast Labs, 2022 to 2023
- Shipped updates."""
    extracted = ExtractedResume.model_validate({"experience": [{"company": "Coast Labs", "title": "Developer"}]})
    roles = validate_and_normalize_extraction(extracted, source_text=source).payload.experience
    assert roles and roles[0].start_date is None and not roles[0].highlights


def test_credential_date_requires_explicit_and_unambiguous_award_evidence() -> None:
    extracted = ExtractedResume.model_validate({"credentials": [
        {"name": "Data Fundamentals", "issuer": "Example Institute"},
        {"name": "Lab Tools", "issuer": "Example Institute"},
        {"name": "Intro Workshop", "issuer": "Example Institute"},
    ]})
    source = """Professional Certifications
Data Fundamentals - Example Institute, 2020
Lab Tools - Example Institute, 2019
Lab Tools - Example Institute, 2021
Intro Workshop - Example Institute, expected 2027"""
    credentials = validate_and_normalize_extraction(extracted, source_text=source).payload.credentials
    assert credentials and [c.date for c in credentials] == ["2020", None, None]


def test_redacted_employer_is_not_used_as_an_evidence_key() -> None:
    payload = ExtractedResume.model_validate({
        "experience": [{"company": "[REDACTED_CONTACT]", "title": "Developer"}],
        "skills": [{"name": "Python"}],
    })
    result = validate_and_normalize_extraction(payload, source_text="Developer\nSkills\nPython")
    assert not result.payload.experience
    assert result.payload.skills and result.payload.skills[0].name == "Python"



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
    extracted = ExtractedResume.model_validate({"experience": [
        {"company": "Coast Labs", "title": "Developer"},
        {"company": "Coast Labs", "title": "Lead"},
        {"company": "Valley Software", "title": "Maintainer"},
    ]})
    result = validate_and_normalize_extraction(extracted, source_text=source)
    assert result.payload.experience
    dates = {(r.company, r.title): (r.start_date, r.end_date) for r in result.payload.experience}
    assert dates[("Coast Labs", "Developer")] == ("2021", "2022")
    assert dates[("Coast Labs", "Lead")] == ("2023", "Present")
    assert dates[("Valley Software", "Maintainer")] == ("2020", "2021")



def test_department_heading_echoes_are_not_roles_but_qualifiers_and_volunteers_survive() -> None:
    source = """Professional Experience
Coast Labs — Platform Developer, Backend Systems (Contract)
Toronto, Canada | 2021 – 2022
Technical Leadership & Community Involvement
Maintainer — Valley Software
Toronto, Canada | 2020 – 2021
"""
    extracted = ExtractedResume.model_validate({"experience": [
        {"company": "Coast Labs", "title": "Platform Developer, Backend Systems"},
        {"company": "Valley Software", "title": "Maintainer"},
        {"company": "Valley Software", "title": "Technical Leadership & Community Involvement"},
        {"company": "Technical Leadership & Community Involvement", "title": "Maintainer"},
    ]})
    result = validate_and_normalize_extraction(extracted, source_text=source).payload
    assert result.experience
    assert [(r.title, r.start_date, r.end_date) for r in result.experience] == [
        ("Platform Developer, Backend Systems", "2021", "2022")
    ]
    # Leadership/community entries are projects, never roles (owner decision, resume-extraction-v14).
    assert result.projects
    assert [(p.name, p.description) for p in result.projects] == [
        ("Maintainer", "Valley Software · Toronto, Canada · 2020 – 2021")
    ]


def test_wrapped_leadership_duties_and_subheadings_are_not_roles() -> None:
    source = """Experience
Developer — Forest Labs | 2018 – 2020
Technical Leadership & Community Involvement
Program Mentor — Lantern Club | 2021 – Present
Contributions
Documented a workshop recipe and prepared a short note on the alternatives
so the workshop team could discuss.
Reviewed an example dispatch list to improve report clarity and
separate data changes from parsing changes.
- Shared notes — revised in 2024
Education
Example College
"""
    payload = ExtractedResume.model_validate({"experience": [
        {"title": "Developer", "company": "Forest Labs", "start_date": "2018", "end_date": "2020"},
        {"title": "Program Mentor", "company": "Lantern Club", "start_date": "2021", "end_date": "Present"},
    ]})

    result = validate_and_normalize_extraction(payload, source_text=source).payload
    roles, projects = result.experience, result.projects

    assert roles is not None
    assert [(r.title, r.company, r.start_date, r.end_date) for r in roles] == [
        ("Developer", "Forest Labs", "2018", "2020"),
    ]
    assert projects is not None
    assert [(p.name, p.description, p.highlights) for p in projects] == [
        ("Program Mentor", "Lantern Club · 2021 – Present", None),
    ]


def test_leadership_recovers_distinct_dated_stints_without_replacing_model_history() -> None:
    source = """Technical Leadership
Volunteer Coordinator — Garden Club (2016 – 2018)
- Organized volunteer signups.
Volunteer Coordinator — Garden Club
North Town | 2021 – 2023
- Scheduled the garden crew.
Library Helper
Planned Portfolio (Not Yet Verified)
Program Mentor — Another Club | 2024 – Present
"""
    payload = ExtractedResume.model_validate({"experience": [
        {"title": "Library Helper", "company": "Local Library", "highlights": ["Catalogued books."]},
    ]})

    result = validate_and_normalize_extraction(payload, source_text=source).payload
    roles, projects = result.experience, result.projects

    assert roles is not None
    assert [(r.title, r.company, r.start_date, r.end_date, r.highlights) for r in roles] == [
        ("Library Helper", "Local Library", None, None, ["Catalogued books."]),
    ]
    assert projects is not None
    assert [(p.name, p.description, p.highlights) for p in projects] == [
        ("Volunteer Coordinator", "Garden Club · 2016 – 2018", ["Organized volunteer signups."]),
        ("Volunteer Coordinator", "Garden Club · North Town · 2021 – 2023", ["Scheduled the garden crew."]),
    ]


_LEADERSHIP_SOURCE = """Experience
Data Developer — Harbor Mills
Lakeview, ON | 2022 – Present
- Built ingestion jobs.
Technical Leadership & Community Involvement
Workshop Mentor — Lakeview Code Club
Lakeview, ON | 2023 – Present
- Ran monthly sessions built around Trail Notes.
Education
North Lake College
"""


def test_omitted_leadership_entry_is_recovered_as_a_project_never_a_role() -> None:  # FLS-02
    payload = ExtractedResume.model_validate({"experience": [
        {"title": "Data Developer", "company": "Harbor Mills", "start_date": "2022", "end_date": "Present"},
    ]})

    result = validate_and_normalize_extraction(payload, source_text=_LEADERSHIP_SOURCE).payload

    assert result.experience is not None
    assert [(r.title, r.company) for r in result.experience] == [("Data Developer", "Harbor Mills")]
    assert result.projects is not None
    assert [(p.name, p.description, p.highlights) for p in result.projects] == [(
        "Workshop Mentor",
        "Lakeview Code Club · Lakeview, ON · 2023 – Present",
        ["Ran monthly sessions built around Trail Notes."],
    )]


def test_leadership_entry_returned_with_a_subtitle_is_not_duplicated() -> None:  # FLS-02
    payload = ExtractedResume.model_validate({
        "experience": [
            {"title": "Data Developer", "company": "Harbor Mills", "start_date": "2022", "end_date": "Present"},
        ],
        "projects": [
            {"name": "Workshop Mentor — Lakeview Code Club", "highlights": ["Ran monthly sessions."]},
        ],
    })

    result = validate_and_normalize_extraction(payload, source_text=_LEADERSHIP_SOURCE).payload

    assert result.experience is not None and len(result.experience) == 1
    assert result.projects is not None
    assert [(p.name, p.description, p.highlights) for p in result.projects] == [
        ("Workshop Mentor", "Lakeview Code Club", ["Ran monthly sessions."]),
    ]


def test_only_explicitly_planned_entries_are_dropped_not_completed_study_named_ones() -> None:  # FLS-01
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
    payload = ExtractedResume.model_validate({
        "experience": [{"title": "Data Developer", "company": "Harbor Mills"}],
        "projects": [{"name": "Tide Board"}, {"name": "Harbor Search — retrieval over harbor logs"}],
        "credentials": [
            {"name": "Machine Learning Foundations", "issuer": "Example Institute", "date": "2023"},
            {"name": "Study Skills Certificate"},
            {"name": "Stream processing"},
        ],
    })

    result = validate_and_normalize_extraction(payload, source_text=source).payload

    assert [p.name for p in result.projects or []] == ["Tide Board"]
    assert [c.name for c in result.credentials or []] == ["Machine Learning Foundations", "Study Skills Certificate"]


# PDF-shaped text: bullet glyphs stripped, body lines wrapped, a one-part leadership heading.
_UNMARKED_SOURCE = """Experience
Data Developer — Harbor Mills
Lakeview, ON | 2022 – Present
Built nightly ingestion jobs for the harbor ledger and
tuned the batch windows.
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


def test_one_part_leadership_heading_is_recovered_once_as_a_project_never_a_role() -> None:  # fix A
    payload = ExtractedResume.model_validate({"experience": [
        {"title": "Data Developer", "company": "Harbor Mills", "start_date": "2022", "end_date": "Present"},
    ]})

    result = validate_and_normalize_extraction(payload, source_text=_UNMARKED_SOURCE).payload

    assert [(r.title, r.company) for r in result.experience or []] == [("Data Developer", "Harbor Mills")]
    assert [(p.name, p.description) for p in result.projects or [] if p.name == "Circle Facilitator"] == [
        ("Circle Facilitator", "Riverton, ON · 2022 – Present"),
    ]
    assert "Circle Facilitator" not in [r.title for r in anchored_role_evidence(_UNMARKED_SOURCE)]


def test_one_part_leadership_heading_returned_by_the_model_is_not_duplicated() -> None:  # fix A
    payload = ExtractedResume.model_validate({
        "experience": [{"title": "Data Developer", "company": "Harbor Mills"}],
        "projects": [{"name": "Circle Facilitator", "highlights": ["Hosted study circles."]}],
    })

    result = validate_and_normalize_extraction(payload, source_text=_UNMARKED_SOURCE).payload

    assert [p.name for p in result.projects or []].count("Circle Facilitator") == 1


def test_wrapped_project_line_mentioning_unverified_does_not_drop_the_next_project() -> None:  # fix B
    payload = ExtractedResume.model_validate({
        "experience": [{"title": "Data Developer", "company": "Harbor Mills"}],
        "projects": [{"name": "Tide Board"}, {"name": "Dock Ledger"}, {"name": "Harbor Oracle"}],
    })

    result = validate_and_normalize_extraction(payload, source_text=_UNMARKED_SOURCE).payload
    verified, planned = partition_planned_lines(_UNMARKED_SOURCE, explicit_only=True)

    assert [p.name for p in result.projects or [] if p.name != "Circle Facilitator"] == ["Tide Board", "Dock Ledger"]
    assert "Dock Ledger" in verified and "Dock Ledger" not in planned
    assert planned == ("RAG — planned portfolio: Harbor Oracle",)


def test_bulleted_planned_portfolio_label_still_drops_its_items_but_not_the_next_bullet() -> None:
    source = """Experience
Data Developer — Harbor Mills | 2022 – Present
Skills
• Languages: Python, SQL
• RAG — planned portfolio: Harbor Oracle, Tide Index
• Data: Dock Ledger
Projects
Tide Board
• Charted harbor tides.
"""
    payload = ExtractedResume.model_validate({
        "experience": [{"title": "Data Developer", "company": "Harbor Mills"}],
        "projects": [{"name": "Tide Board"}, {"name": "Harbor Oracle"}, {"name": "Dock Ledger"}],
        "credentials": [{"name": "Tide Index"}],
    })

    result = validate_and_normalize_extraction(payload, source_text=source).payload
    _, planned = partition_planned_lines(source, explicit_only=True)

    assert planned == ("• RAG — planned portfolio: Harbor Oracle, Tide Index",)
    assert [p.name for p in result.projects or []] == ["Tide Board", "Dock Ledger"]
    assert result.credentials == []


def test_leadership_bullet_mentioning_unverified_does_not_drop_later_leadership_entries() -> None:  # review R1
    source = """Experience
Data Developer — Harbor Mills | 2022 – Present
Technical Leadership & Community Involvement
Survey Lead — Riverton Rowing Club
Riverton, ON | 2019 – 2021
• Reviewed unverified race times with the board before each season.
Workshop Mentor — Lakeview Code Club
Lakeview, ON | 2023 – Present
• Ran monthly sessions.
Education
North Lake College
"""
    payload = ExtractedResume.model_validate({"experience": [{"title": "Data Developer", "company": "Harbor Mills"}]})

    result = validate_and_normalize_extraction(payload, source_text=source).payload

    assert [p.name for p in result.projects or []] == ["Survey Lead", "Workshop Mentor"]


def test_bullet_starting_with_a_planned_phrase_but_no_label_stays_verified() -> None:  # review R3
    source = """Projects
Tide Board
• Planned development of a tide API with harbor partners.
• RAG — planned portfolio: Harbor Oracle
"""
    for explicit_only in (True, False):
        verified, planned = partition_planned_lines(source, explicit_only=explicit_only)
        assert "• Planned development of a tide API with harbor partners." in verified
        assert planned == ("• RAG — planned portfolio: Harbor Oracle",)
