"""Intake truthfulness, PDF text parsing and deterministic recovery (synthetic)."""

from __future__ import annotations

from datetime import UTC, datetime
from itertools import count
from typing import Any

import pytest

from job_automation.candidate.domain.extraction import (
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
from job_automation.candidate.domain.privacy import extract_and_scrub_local_pii
from job_automation.candidate.domain.skill_names import PlainSkillNames, match_text
from job_automation.skills.domain.models import CandidateSkill
from tests.support.intake_fakes import MemoryRepo, load_resume

_NOW = datetime(2026, 12, 15, 12, tzinfo=UTC)


def _extract(source: str, payload: ExtractedResume, **mapping: Any) -> Candidate:
    """The model's answer checked against the source, then mapped to a profile."""
    ids = count(1)
    normalized = validate_and_normalize_extraction(payload, source_text=source)
    candidate, _, _ = map_extracted_resume_indexed(
        normalized.payload, id_factory=lambda prefix: f"{prefix}-{next(ids)}", **mapping
    )
    return candidate


def _payload(**sections: object) -> ExtractedResume:
    return ExtractedResume.model_validate({"first_name": "Pat", "last_name": "Doe", **sections})


def test_planned_and_study_skills_are_excluded_and_purged_on_the_next_load() -> None:
    source = (
        "Pat Doe\nTECHNICAL SKILLS\nLanguages: Python, SQL\n\nEXPERIENCE\nAcme Corp — Developer (2023 – Present)\n"
        "- Built backend services with Python and SQL.\n\nPlanned Portfolio Development (Not Yet Verified)\n"
        "- Build RAG service using vector and lexical retrieval in Python.\nCurrent study: GraphRAG\n"
    )
    role = {"company": "Acme Corp", "title": "Developer", "skills": ["Python", "SQL", "RAG"]}
    vector = "vector and lexical retrieval"
    planned = {"name": "Planned Portfolio Development (Not Yet Verified)", "skills": ["RAG", vector, "Python"]}
    stated = {"Python": "Languages", "RAG": "Planned", vector: "Planned", "GraphRAG": "Current study"}
    skills = [{"name": name, "source_category": category} for name, category in stated.items()]
    payload = _payload(experience=[role], projects=[planned], skills=skills)
    candidate = _extract(source, payload)
    assert {sk.name for sk in candidate.skills} == {"Python", "SQL"}

    # Re-loading over a profile that holds previously leaked planned skills purges them.
    leaked = [CandidateSkill(candidate_skill_id=f"csk-{name}", name=name) for name in ("RAG", "GraphRAG")]
    dirty = candidate.model_copy(update={"revision": 1, "skills": [*candidate.skills, *leaked]})
    repo = MemoryRepo(initial=dirty, review=IntakeReviewState(base_revision=1))
    saved = load_resume(repo, source, payload, now=_NOW, revision=1, owner_name="Pat Doe")
    assert {sk.name for sk in saved.skills} == {"Python", "SQL"}


@pytest.mark.parametrize(
    "line",
    [
        "No completed hands-on implementation of Kafka.",
        "No hands-on implementation of Terraform.",
        "Planned: Rust",
        "Status: Planned Kubernetes",
    ],
)
def test_unverified_phrasings_are_never_verified(line: str) -> None:
    verified, unverified = partition_planned_lines(f"Pat Doe\nPROJECTS\nQueryBridge\n{line}\n")
    assert line in unverified and line not in verified


def test_a_prototype_status_keeps_completed_project_skills() -> None:
    source = (
        "Pat Doe\nPROJECTS\nQueryBridge\nPython, FastAPI, SQLite\n2025 · github.com/pat/qb\n"
        "Status: Early-stage prototype\n"
    )
    project = {"name": "QueryBridge", "skills": ["Python", "FastAPI", "SQLite"]}
    candidate = _extract(source, _payload(projects=[project]), tech_stacks=project_tech_stacks(source))
    cleaned = clean_candidate_skills(candidate.skills, names=PlainSkillNames(), source_text=source)
    assert {sk.name for sk in cleaned} == {"Python", "FastAPI", "SQLite"}
    assert candidate.projects[0].tech_stack == "Python, FastAPI, SQLite"  # a plain line under the name
    assert candidate.projects[0].highlights == ["Status: Early-stage prototype"]


def test_pdf_glyph_cleanup_categories_and_wrapped_slash_phrases() -> None:
    text = (
        "TECHNICAL SKILLS\n\x7f Backend & APIs: ASP.NET Core, Entity Framework\nCore, RESTful APIs\n"
        "\x7f Architecture: Unit/Integration Testing, CI/CD, Git/GitHub\n"
    )
    backend = dict.fromkeys(["ASP.NET Core", "Entity Framework Core", "RESTful APIs"], "Backend & APIs")
    design = dict.fromkeys(["Unit/Integration Testing", "CI/CD", "Git", "GitHub"], "Architecture")
    assert dict(section_skills(text)) == {**backend, **design}
    assert match_text("\x7f\ue001Entity Framework Core\x00") == "entity framework core"


def test_a_header_contact_line_is_read_and_removed_but_a_job_location_stays() -> None:
    text = (
        "Pat Doe\nToronto, ON, Canada · +1 416-555-0100 · pat@example.test\n\nEXPERIENCE\n"
        "Acme Corp · Toronto, ON, Canada\n"
    )
    local = extract_and_scrub_local_pii(text)
    assert (local.city, local.region, local.country) == ("Toronto", "ON", "Canada")
    assert (local.phone_number, local.email) == ("+1 416-555-0100", "pat@example.test")
    header, body = local.llm_safe_text.split("EXPERIENCE", 1)
    for private in ("Toronto", "416-555-0100", "pat@example.test", "·"):
        assert private not in header
    assert "Acme Corp · Toronto, ON, Canada" in body


def test_project_education_credential_and_leadership_fields_are_recovered() -> None:
    source = (
        "Pat Doe\npat@example.test\n\nEXPERIENCE\nSenior Developer, Acme Corp\n"
        "Toronto, ON, Canada · 2022 – Present\n- Delivered core services\n\nPROJECTS\n"
        "QueryBridge — Local SQL Assistant\n2025 · github.com/pat/qb\n- Built deterministic SQL planner\n"
        "Technologies: Python, FastAPI, SQLite\nStatus: Prototype\n\nEDUCATION\nState University\n"
        "B.Sc. in Computer Science (2018 – 2022)\n\nCERTIFICATIONS\nAzure Fundamentals — Microsoft\n\n"
        "TECHNICAL LEADERSHIP & COMMUNITY INVOLVEMENT\nOpen Source Maintainer — LocalTools (2023 – Present)\n"
        "- Reviewed community pull requests\n\nPlanned Portfolio Development (Not Yet Verified)\n"
        "- Build RAG service using vector and lexical retrieval.\nCPD\nCurrent study: GraphRAG\n"
    )
    role = {"company": "Acme Corp", "title": "Senior Developer", "start_date": "2022", "end_date": "Present"}
    project = {
        "name": "QueryBridge — Local SQL Assistant",
        "links": [{"type": "github", "url": "https://github.com/pat/qb"}],
    }
    education = {"institution": "State University", "program": "B.Sc. in Computer Science"}
    credentials = [{"name": "Azure Fundamentals — Microsoft"}, {"name": "CPD Study Track", "skills": ["GraphRAG"]}]
    payload = _payload(
        experience=[role], projects=[project], education=[education], credentials=credentials,
        skills=[{"name": "Python"}, {"name": "GraphRAG"}],
    )  # fmt: skip
    candidate = _extract(
        source, payload, local_pii=extract_and_scrub_local_pii(source), tech_stacks=project_tech_stacks(source)
    )
    bridge, maintainer = candidate.projects
    assert bridge.tech_stack == "Python, FastAPI, SQLite" and "Status: Prototype" in bridge.highlights
    assert (maintainer.name, maintainer.description, maintainer.highlights) == (
        "Open Source Maintainer", "LocalTools · 2023 – Present", ["Reviewed community pull requests"],
    )  # fmt: skip
    assert [p.title for e in candidate.employment for p in e.positions] == ["Senior Developer"]
    assert (candidate.education[0].credential, candidate.education[0].program) == ("B.Sc.", "Computer Science")
    assert candidate.employment[0].positions[0].location == Location(city="Toronto", region="ON", country="Canada")
    assert candidate.credentials[0].issuer == "Microsoft"
    assert [sk.name for sk in candidate.skills] == ["Python"]


@pytest.mark.parametrize(
    ("raw", "region"), [("Toronto, Ontario, Canada", "Ontario"), ("Toronto, ON, Canada (Hybrid)", "ON")]
)
def test_three_part_and_hybrid_locations(raw: str, region: str) -> None:
    assert normalize_position_location(raw) == (Location(city="Toronto", region=region, country="Canada"), False)


@pytest.mark.parametrize(
    ("program", "credential", "expected_program"),
    [
        ("Master of Science in Data Science", "Master of Science", "Data Science"),
        ("Bachelor of Science", "Bachelor of Science", None),
    ],
)
def test_long_form_degrees_split_without_a_greedy_program(
    program: str, credential: str, expected_program: str | None
) -> None:
    education = {"institution": "State University", "program": program}
    candidate = _extract(f"EDUCATION\nState University\n{program}\n", _payload(education=[education]))
    assert (candidate.education[0].credential, candidate.education[0].program) == (credential, expected_program)
