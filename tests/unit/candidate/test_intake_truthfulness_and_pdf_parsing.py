"""S38-01..S38-03: intake truthfulness, PDF/PII parsing, and deterministic recovery."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from datetime import UTC, datetime
from itertools import count
from typing import Any

import pytest

from job_automation.candidate.domain.extraction import (
    _extract_status_caveats,
    clean_candidate_skills,
    map_extracted_resume_indexed,
    normalize_position_location,
    partition_planned_lines,
    project_tech_stacks,
    section_skills,
    validate_and_normalize_extraction,
)
from job_automation.candidate.domain.intake import ExtractedResume, IntakeReviewState
from job_automation.candidate.domain.models import Candidate, Location
from job_automation.candidate.domain.privacy import (
    extract_and_scrub_local_pii,
    sanitize_redacted_values,
)
from job_automation.candidate.domain.skill_names import PlainSkillNames, match_text
from job_automation.skills.domain.models import CandidateSkill
from tests.support.intake_fakes import MemoryRepo, load_resume

_NOW = datetime(2026, 12, 15, 12, tzinfo=UTC)


def _ids() -> Callable[[str], str]:
    counter = count(1)
    return lambda prefix: f"{prefix}-{next(counter)}"


def _extract(source: str, payload: ExtractedResume, **mapping: Any) -> Candidate:
    """The model's answer checked against the source, then mapped to a profile."""
    normalized = validate_and_normalize_extraction(payload, source_text=source)
    candidate, _, _ = map_extracted_resume_indexed(normalized.payload, id_factory=_ids(), **mapping)
    return candidate


def _payload(**sections: object) -> ExtractedResume:
    return ExtractedResume.model_validate({"first_name": "Pat", "last_name": "Doe", **sections})


def test_planned_and_study_skills_excluded_preserving_verified() -> None:  # S38-01
    source = (
        "Pat Doe\n"
        "TECHNICAL SKILLS\n"
        "Languages: Python, SQL\n\n"
        "EXPERIENCE\n"
        "Acme Corp — Developer (2023 – Present)\n"
        "- Built backend services with Python and SQL.\n\n"
        "Planned Portfolio Development (Not Yet Verified)\n"
        "- Build RAG service using vector and lexical retrieval in Python.\n"
        "Current study: GraphRAG\n"
    )
    role = {
        "company": "Acme Corp", "title": "Developer", "start_date": "2023", "end_date": "Present",
        "skills": ["Python", "SQL", "RAG"],
    }  # fmt: skip
    planned = {
        "name": "Planned Portfolio Development (Not Yet Verified)",
        "skills": ["RAG", "vector and lexical retrieval", "Python"],
    }
    categories = (
        ("Python", "Languages"), ("SQL", "Languages"), ("RAG", "Planned"),
        ("vector and lexical retrieval", "Planned"), ("GraphRAG", "Current study"),
    )  # fmt: skip
    payload = _payload(
        experience=[role], projects=[planned],
        skills=[{"name": name, "source_category": category} for name, category in categories],
    )  # fmt: skip
    candidate = _extract(source, payload)
    names = {sk.name for sk in candidate.skills}
    assert {"Python", "SQL"} <= names
    assert "RAG" not in names
    assert "vector and lexical retrieval" not in names
    assert "GraphRAG" not in names

    # Re-load over a dirty DB containing previously leaked planned skills purges them.
    dirty_candidate = candidate.model_copy(
        update={
            "revision": 1,
            "skills": [
                *candidate.skills,
                CandidateSkill(candidate_skill_id="csk-leaked-rag", name="RAG"),
                CandidateSkill(candidate_skill_id="csk-leaked-graphrag", name="GraphRAG"),
            ],
        }
    )
    repo = MemoryRepo(initial=dirty_candidate, review=IntakeReviewState(base_revision=1))
    saved = load_resume(repo, source, payload, now=_NOW, revision=1, owner_name="Pat Doe")
    saved_names = {sk.name for sk in saved.skills}
    assert {"Python", "SQL"} <= saved_names
    assert "RAG" not in saved_names
    assert "GraphRAG" not in saved_names
    assert "vector and lexical retrieval" not in saved_names

    # F2: unverified phrasings must route to unverified_lines, never verified_lines.
    variant_source = (
        "Pat Doe\n"
        "PROJECTS\n"
        "QueryBridge\n"
        "- Local SQL assistant\n"
        "No completed hands-on implementation of Kafka.\n"
        "No hands-on implementation of Terraform.\n"
        "Planned: Rust\n"
        "Status: Planned Kubernetes\n"
    )
    verified_lines, unverified_lines = partition_planned_lines(variant_source)
    assert "No completed hands-on implementation of Kafka." in unverified_lines
    assert "No hands-on implementation of Terraform." in unverified_lines
    assert "Planned: Rust" in unverified_lines
    assert "Status: Planned Kubernetes" in unverified_lines
    assert not any("Kafka" in line or "Terraform" in line or "Rust" in line or "Kubernetes" in line
                   for line in verified_lines)


def test_prototype_status_caveat_keeps_completed_project_skills() -> None:  # S38-01
    source = (
        "Pat Doe\n"
        "EXPERIENCE\n"
        "Acme Corp — Engineer (2023 – Present)\n"
        "- Built APIs with Python and FastAPI.\n\n"
        "PROJECTS\n"
        "QueryBridge\n"
        "2025 · github.com/pat/qb\n"
        "- Local SQL assistant\n"
        "Technologies: Python, FastAPI, SQLite\n"
        "Status: Early-stage prototype\n"
    )
    role = {
        "company": "Acme Corp", "title": "Engineer", "start_date": "2023", "end_date": "Present",
        "skills": ["Python", "FastAPI"],
    }  # fmt: skip
    project = {
        "name": "QueryBridge",
        "highlights": ["Local SQL assistant", "Status: Early-stage prototype"],
        "skills": ["Python", "FastAPI", "SQLite"],
    }
    payload = _payload(experience=[role], projects=[project], skills=[])
    candidate = _extract(source, payload, tech_stacks=project_tech_stacks(source))
    cleaned = clean_candidate_skills(candidate.skills, names=PlainSkillNames(), source_text=source)
    assert {"Python", "FastAPI", "SQLite"} <= {sk.name for sk in cleaned}


def test_pdf_glyph_cleanup_categories_and_wrapped_slash_phrases() -> None:  # S38-02
    text = (
        "TECHNICAL SKILLS\n"
        "\x7f Backend & APIs: ASP.NET Core, Entity Framework\n"
        "Core, RESTful APIs\n"
        "\x7f Architecture: Unit/Integration Testing, CI/CD, Git/GitHub\n"
    )
    skills = dict(section_skills(text))
    assert skills == {
        "ASP.NET Core": "Backend & APIs",
        "Entity Framework Core": "Backend & APIs",
        "RESTful APIs": "Backend & APIs",
        "Unit/Integration Testing": "Architecture",
        "CI/CD": "Architecture",
        "Git": "Architecture",
        "GitHub": "Architecture",
    }
    assert match_text("\x7f\ue001Entity Framework Core\x00") == "entity framework core"


def test_header_middle_dot_contact_extracts_city_region_only() -> None:  # S38-02
    text = (
        "Pat Doe\n"
        "Toronto, ON, Canada · +1 416-555-0100 · pat@example.test\n\n"
        "EXPERIENCE\n"
        "Acme Corp · Toronto, ON, Canada\n"
    )
    local = extract_and_scrub_local_pii(text)
    assert (local.city, local.region, local.country) == ("Toronto", "ON", "Canada")
    assert local.phone_number == "+1 416-555-0100"
    assert local.email == "pat@example.test"
    header_part, body_part = local.llm_safe_text.split("EXPERIENCE", 1)
    assert "Toronto" not in header_part
    assert "416-555-0100" not in header_part
    assert "pat@example.test" not in header_part
    assert "·" not in header_part
    assert "Acme Corp · Toronto, ON, Canada" in body_part
    # Single-field payload strings must not have body locations wiped by header rule.
    assert sanitize_redacted_values({"location": "Toronto, ON, Canada"}) == {"location": "Toronto, ON, Canada"}


def test_extract_and_scrub_local_pii_signature_and_separated_value_sanitization() -> None:  # F1
    assert list(inspect.signature(extract_and_scrub_local_pii).parameters) == ["decoded_text"]
    for location in ("Acme Corp · Toronto, ON, Canada", "Toronto, ON, Canada | Hybrid"):
        assert sanitize_redacted_values({"location": location}) == {"location": location}


def test_project_tech_stack_fields_status_caveat_and_leadership() -> None:  # S38-03
    source = (
        "Pat Doe\n"
        "pat@example.test\n\n"
        "EXPERIENCE\n"
        "Senior Developer, Acme Corp\n"
        "Toronto, ON, Canada · 2022 – Present\n"
        "- Delivered core services\n\n"
        "PROJECTS\n"
        "QueryBridge — Local SQL Assistant\n"
        "2025 · github.com/pat/qb\n"
        "- Built deterministic SQL planner\n"
        "Technologies: Python, FastAPI, SQLite\n"
        "Status: Prototype\n\n"
        "EDUCATION\n"
        "State University\n"
        "B.Sc. in Computer Science (2018 – 2022)\n\n"
        "CERTIFICATIONS\n"
        "Azure Fundamentals — Microsoft\n\n"
        "TECHNICAL LEADERSHIP & COMMUNITY INVOLVEMENT\n"
        "Open Source Maintainer — LocalTools (2023 – Present)\n"
        "- Reviewed community pull requests\n\n"
        "CPD\n"
        "Current study: GraphRAG\n"
    )
    role = {
        "company": "Acme Corp", "title": "Senior Developer", "location": None, "start_date": "2022",
        "end_date": "Present", "highlights": ["Delivered core services"], "skills": ["Python"],
    }  # fmt: skip
    project = {
        "name": "QueryBridge — Local SQL Assistant",
        "highlights": ["Built deterministic SQL planner"],
        "links": [{"type": "github", "url": "https://github.com/pat/qb"}],
        "skills": ["Python", "FastAPI", "SQLite"],
    }
    education = {
        "institution": "State University", "program": "B.Sc. in Computer Science", "credential": None,
        "start_date": "2018", "end_date": "2022",
    }  # fmt: skip
    payload = _payload(
        experience=[role], projects=[project], education=[education],
        credentials=[
            {"name": "Azure Fundamentals — Microsoft", "issuer": None},
            {"name": "CPD Study Track", "skills": ["GraphRAG"]},
        ],
        skills=[{"name": "Python"}, {"name": "GraphRAG"}],
    )  # fmt: skip
    candidate = _extract(
        source, payload, local_pii=extract_and_scrub_local_pii(source), tech_stacks=project_tech_stacks(source)
    )
    assert candidate.projects[0].tech_stack == "Python, FastAPI, SQLite"
    assert "Status: Prototype" in candidate.projects[0].highlights
    assert candidate.education[0].credential == "B.Sc."
    assert candidate.education[0].program == "Computer Science"
    assert candidate.employment[0].positions[0].location == Location(city="Toronto", region="ON", country="Canada")
    assert candidate.credentials[0].issuer == "Microsoft"
    # Leadership/community entries are projects, never positions (owner decision, resume-extraction-v14).
    assert any(
        project.name == "Open Source Maintainer"
        and project.description == "LocalTools · 2023 – Present"
        and project.highlights == ["Reviewed community pull requests"]
        for project in candidate.projects
    )
    assert not any(pos.title == "Open Source Maintainer" for emp in candidate.employment for pos in emp.positions)
    assert "GraphRAG" not in {sk.name for sk in candidate.skills}

    # Hybrid and 3-part location normalization
    assert normalize_position_location("Toronto, Ontario, Canada") == (
        Location(city="Toronto", region="Ontario", country="Canada"),
        False,
    )
    assert normalize_position_location("Toronto, ON, Canada (Hybrid)") == (
        Location(city="Toronto", region="ON", country="Canada"),
        False,
    )


def test_leadership_recovery_stops_at_planned_sections() -> None:  # F1
    source = (
        "Pat Doe\n"
        "pat@example.test\n\n"
        "TECHNICAL LEADERSHIP & COMMUNITY INVOLVEMENT\n"
        "Open Source Maintainer — LocalTools (2023 – Present)\n"
        "- Reviewed community pull requests\n\n"
        "Planned Portfolio Development (Not Yet Verified)\n"
        "- Build RAG service using vector and lexical retrieval.\n"
        "Current study: GraphRAG\n"
    )
    candidate = _extract(source, _payload(experience=[], skills=[]))
    assert not candidate.employment  # leadership entries are projects, never positions
    project_text = [
        f"{project.name} {project.description} {' '.join(project.highlights)}" for project in candidate.projects
    ]
    assert any("Open Source Maintainer" in text and "LocalTools" in text for text in project_text)
    for text in project_text:
        assert "Planned" not in text
        assert "GraphRAG" not in text
        assert "Current study" not in text
        assert "Community Involvement Planned" not in text
    assert not any("Planned Portfolio" in text or "Current study" in text for text in project_text)


@pytest.mark.parametrize(
    ("program", "credential", "expected_program"),
    [
        ("Bachelor of Science in Computer Science", "Bachelor of Science", "Computer Science"),
        ("Master of Science in Data Science", "Master of Science", "Data Science"),
        ("Bachelor of Science", "Bachelor of Science", None),
    ],
)
def test_long_form_degree_credentials_split_without_greedy_program(  # F3
    program: str, credential: str, expected_program: str | None
) -> None:
    education = {"institution": "State University", "program": program, "credential": None}
    candidate = _extract(f"EDUCATION\nState University\n{program}\n", _payload(education=[education], skills=[]))
    assert candidate.education[0].credential == credential
    assert candidate.education[0].program == expected_program


def test_plain_stack_line_under_project_name_does_not_become_caveat_key() -> None:  # F4-R1
    source = "PROJECTS\nQueryBridge\nPython, FastAPI, SQLite\nStatus: Prototype\n"
    assert _extract_status_caveats(source) == {match_text("QueryBridge"): "Status: Prototype"}
    assert project_tech_stacks(source) == {match_text("QueryBridge"): "Python, FastAPI, SQLite"}
