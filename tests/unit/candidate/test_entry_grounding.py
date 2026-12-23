"""A value the entry's own lines do not support is emptied; a different spelling of a stated one is kept."""

from typing import Any

import pytest

from job_automation.candidate.domain.extraction import validate_and_normalize_extraction
from job_automation.candidate.domain.intake import ExtractedResume

_SOURCE = """Professional Experience
Data Developer, Harbor Mills
2024 – 2025
• Built remote sensing dashboards.
Analyst, Tide Works — Halifax, NS
Jan 2020 – Mar 2021
• Wrote reports.
Projects
Dock Ledger
Python. Tracked berth bookings in a small web app.
Education
North Lake College
Diploma, Marine Studies, 2018
Certifications
Harbor Safety Ticket, 2019
"""


def _checked(source: str, **sections: object) -> dict[str, Any]:
    payload = ExtractedResume.model_validate(sections)
    kept = validate_and_normalize_extraction(payload, source_text=source).payload
    return kept.model_dump(exclude_none=True)


def _role(company: str, title: str, **fields: object) -> dict[str, object]:
    return {"company": company, "title": title, **fields}


def test_invented_values_are_emptied_in_every_section() -> None:
    result = _checked(
        _SOURCE,
        location_country="Germany",
        experience=[
            # the place is the next entry's and "remote" is only a word in a duty
            _role("Harbor Mills", "Data Developer", location="Remote", employment_type="Remote",
                  highlights=["Managed 40 engineers in Berlin."], skills=["Kubernetes"]),
            _role("Orbit Labs", "Director", start_date="2001", end_date="2002"),
        ],
        projects=[{"name": "Dock Ledger", "description": "Fraud engine for banks", "skills": ["Rust"]}],
        skills=[{"name": "COBOL"}],
        education=[{"institution": "North Lake College", "program": "Astrophysics", "credential": "PhD",
                    "location": "Boston, MA", "start_date": "2001-09", "end_date": "2030",
                    "end_date_status": "expected", "coursework": ["Quantum Optics"]}],
        credentials=[{"name": "Harbor Safety Ticket", "issuer": "Red Cross", "date": "2022-05",
                      "description": "Top of class"}],
        languages=[{"name": "Japanese", "proficiency": "Native"}],
        interests=["Skydiving"],
    )  # fmt: skip
    assert result["experience"] == [
        {"company": "Harbor Mills", "title": "Data Developer", "start_date": "2024", "end_date": "2025",
         "highlights": ["Built remote sensing dashboards."], "skills": []}
    ]  # fmt: skip
    assert result["projects"] == [{"name": "Dock Ledger", "skills": []}]
    assert result["education"] == [{"institution": "North Lake College", "coursework": []}]
    assert result["credentials"] == [{"name": "Harbor Safety Ticket"}]
    assert not result["skills"] and not result["languages"] and not result["interests"]
    assert "location_country" not in result


@pytest.mark.parametrize("location", ["Halifax, NS", "Remote"])
def test_a_place_is_not_borrowed_from_another_entry(location: str) -> None:
    source = _SOURCE.replace("Halifax, NS", location)
    roles = _checked(source, experience=[
        _role("Harbor Mills", "Data Developer", location=location, employment_type=location),
        _role("Tide Works", "Analyst", location=location),
    ])["experience"]  # fmt: skip
    assert [(r.get("location"), r.get("employment_type")) for r in roles] == [(None, None), (location, None)]


def test_a_stated_value_in_another_spelling_is_kept() -> None:
    source = """EXPERIENCE
Montréal Robotics Inc. — Software Engineering Internship
Toronto, Ontario (Co-op) | Jan 2024 – 04/2025
• Developed REST APIs with Node.js and reduced build
time by 30%.
Harbor Mills — Halifax, NS, Canada
Senior Developer
2022-03 to Present
• Shipped the billing service.
Developer
2020 to 2022
• Fixed defects.
EDUCATION
North Lake College, Vancouver, BC
BSc Computer Science, Expected June 2027
"""
    roles = [
        _role("Montreal Robotics Inc", "Software Engineering Intern", location="Toronto, ON",
              employment_type="Internship", start_date="2024-01", end_date="2025-04",
              highlights=["Developed REST APIs with Node.js, reducing build time by 30%."],
              skills=["REST API", "NodeJS"]),
        _role("Harbor Mills", "Senior Developer", location="Halifax, Nova Scotia, Canada",
              start_date="2022-03", end_date="Present"),
        _role("Harbor Mills", "Developer", location="Halifax, NS", start_date="2020", end_date="2022"),
    ]  # fmt: skip
    school = {"institution": "North Lake College", "program": "Computer Science",
              "credential": "Bachelor of Science", "location": "Vancouver, British Columbia",
              "end_date": "2027-06", "end_date_status": "expected"}  # fmt: skip
    result = _checked(source, location_country="Canada", experience=roles, education=[school])
    assert result["experience"] == roles
    assert result["education"] == [school]
    assert result["location_country"] == "Canada"


def test_a_part_the_source_does_not_give_is_cut_not_the_whole_value() -> None:
    source = """Experience
Developer, Coast Labs, Toronto, ON, Summer 2023 – 2024
"""
    role = _role("Coast Labs", "Developer", location="Toronto, ON, Germany", start_date="2023-06", end_date="2024")
    kept = _checked(source, experience=[role])["experience"][0]
    assert (kept["location"], kept["start_date"], kept["end_date"]) == ("Toronto, ON", "2023", "2024")


def test_a_shorter_title_at_one_employer_does_not_take_the_senior_entrys_values() -> None:
    source = """Experience
Harbor Mills
Senior Developer, Halifax, NS
2022 – Present
• Led the billing rewrite.
Developer
2020 – 2022
• Fixed defects.
"""
    roles = _checked(source, experience=[
        _role("Harbor Mills", "Senior Developer", location="Halifax, NS"),
        _role("Harbor Mills", "Developer", location="Halifax, NS", highlights=["Fixed defects."],
              start_date="2020", end_date="2022"),
    ])["experience"]  # fmt: skip
    assert [r.get("location") for r in roles] == ["Halifax, NS", None]
    stated = (roles[1]["start_date"], roles[1]["end_date"], roles[1]["highlights"])
    assert stated == ("2020", "2022", ["Fixed defects."])
