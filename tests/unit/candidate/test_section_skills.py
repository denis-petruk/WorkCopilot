"""Resume section skills and headingless extraction."""

from __future__ import annotations

from job_automation.candidate.domain.extraction import section_skills, validate_and_normalize_extraction
from job_automation.candidate.domain.intake import ExtractedResume
from job_automation.infrastructure.llm.job_inference import chunk_jd
from job_automation.shared.llm import (
    salvage,
)


def test_section_skills_split_compounds_and_take_the_category_from_the_label() -> None:  # EQ-03
    text = (
        "Pat Doe\nTechnical Skills\nLanguages: Python; Go, SQL and NoSQL\n"
        "Tools: Git/GitHub, HTML/CSS, CI/CD, UI/UX, Docker (Compose, v2), Python (5 years)\nExperience\nAcme, Dev\n"
    )
    got = dict(section_skills(text))
    assert list(got) == [
        "Python", "Go", "SQL", "NoSQL", "Git", "GitHub", "HTML", "CSS", "CI/CD", "UI/UX", "Docker", "Compose",
    ]  # fmt: skip
    assert got["Go"] == "Languages" and got["GitHub"] == "Tools" and "v2" not in "".join(got)


def test_section_skills_layouts_and_no_leak_past_the_section() -> None:  # EQ-03
    assert section_skills("Skills: Python, Rust\nEmail: x@y\nSummary, with comma") == (
        ("Python", "Skills"), ("Rust", "Skills")
    )
    assert section_skills("Skills\nPython, Go\n- Rust\nEducation\nBSc, Uni") == (
        ("Python", "Skills"), ("Go", "Skills"), ("Rust", "Skills")
    )
    assert section_skills("No such section\nPython, Go") == ()


def test_missing_section_skills_are_added_without_duplicates() -> None:  # EQ-03
    payload = ExtractedResume.model_validate(
        {"skills": [{"name": "python", "source_category": "Skills"}], "experience": [
            {"company": "Acme", "title": "Dev", "skills": ["Rust"]}]}
    )
    source = "Skills\nPython, Rust, Node.js/Express, Kafka\n"
    got = validate_and_normalize_extraction(payload, source_text=source).payload
    # Rust is also on an entry: the label still gives it a category
    assert [(s.name, s.source_category) for s in got.skills or []] == [
        ("python", "Skills"), ("Rust", "Skills"), ("Node.js", "Skills"), ("Express", "Skills"), ("Kafka", "Skills")
    ]


def test_a_bad_date_keeps_the_entry_and_the_rest_of_the_résumé() -> None:  # EQ-05
    data = {"experience": [{"company": "Acme", "title": "Dev", "start_date": 2019, "skills": ["Go"]}], "skills": []}
    got = salvage(ExtractedResume, data)
    assert got is not None and got.experience is not None
    assert (got.experience[0].title, got.experience[0].start_date, got.experience[0].skills) == ("Dev", None, ["Go"])


def test_headingless_signals() -> None:  # JE-02
    prose = "\n".join(f"We build things for customers number {i} every day." for i in range(200))
    signals = "5+ years of backend work\nMust have Python experience\nKubernetes is a plus"
    chunks = chunk_jd(prose + "\n" + signals, ("Python",))
    assert "5+ years of backend work" in chunks.requirements
    assert "Must have Python experience" in chunks.requirements
    assert "Kubernetes is a plus" in chunks.requirements
    assert len(chunks.unlabeled) <= 1500


def test_headingless_prose() -> None:  # JE-02
    prose = "\n".join(f"We build things for customers number {i} every day." for i in range(200))
    chunks = chunk_jd(prose, ())
    assert chunks.requirements == ""
    assert 0 < len(chunks.unlabeled) <= 1500


def test_headingless_skill_line_survives_the_cap() -> None:  # JE-02
    prose = "\n".join(f"We build things for customers number {i} every day." for i in range(200))
    chunks = chunk_jd(prose + "\nGo, Rust and Terraform on AWS\n", ("Go", "Rust", "Terraform"))
    assert "Go, Rust and Terraform on AWS" in chunks.requirements
