"""Stage 25 S25-01: résumé skills group by category first, then the complete name map, deduped by normalised name."""

from __future__ import annotations

from typing import Any

import pytest

from job_automation.candidate.domain.models import Candidate
from job_automation.tailoring.domain import documents
from job_automation.tailoring.domain.documents import normalise_skill_name, select_evidence, skill_group

_UNCATEGORISED = (
    "T-SQL",
    "SQL Server",
    "SSIS",
    "SSMS",
    "xUnit",
    "MSTest",
    "TDD",
    "HTML5",
    "CSS",
    "React",
    "Azure App Service",
    "GitHub Actions",
    "CI/CD",
    "Tableau",
    "Excel",
    "Git",
    "ASP.NET Core",
)


@pytest.fixture(autouse=True)
def _all_skills_fill(monkeypatch: pytest.MonkeyPatch) -> None:
    # Without query terms only _SKILL_FLOOR skills are kept; lift the floor so every synthetic skill is grouped.
    monkeypatch.setattr(documents, "_SKILL_FLOOR", 50)


def _candidate(skills: list[tuple[str, str | None]]) -> Candidate:
    data: dict[str, Any] = {
        "candidate_id": "c1",
        "intake_status": "ready",
        "personal_info": {
            "first_name": "Mina",
            "last_name": "Example",
            "email": "m@example.test",
            "phone_number": "555-0100",
            "location": {"city": "Toronto", "region": "ON"},
        },
        "links": [],
        "employment": [],
        "skills": [
            {"candidate_skill_id": f"s{i}", "name": n, "source_category": c}
            for i, (n, c) in enumerate(skills)
        ],
        "credentials": [],
        "education": [],
        "languages": [],
        "projects": [],
    }
    return Candidate.model_validate(data)


def _groups(skills: list[tuple[str, str | None]]) -> dict[str, tuple[str, ...]]:
    facts = select_evidence(_candidate(skills), ())
    return dict(facts.skill_groups)


def test_skills_grouped_by_category_then_name_map() -> None:
    groups = _groups(
        [("Power BI", "Databases")] + [(n, None) for n in _UNCATEGORISED]
    )
    databases = groups["Databases"]
    for name in ("Power BI", "T-SQL", "SQL Server", "SSIS", "SSMS"):
        assert name in databases
    for name in ("Tableau", "Excel"):
        assert name in groups["Data & BI"]
    testing = groups["Testing"]
    for name in ("xUnit", "MSTest", "TDD"):
        assert name in testing
    assert "React" in groups["Frontend"] and "HTML5" in groups["Frontend"] and "CSS" in groups["Frontend"]
    assert "ASP.NET Core" in groups["Backend & APIs"]
    for name in ("Azure App Service", "GitHub Actions", "CI/CD", "Git"):
        assert name in groups["Cloud & DevOps"]


def test_other_only_for_unknown_and_last() -> None:
    skills: list[tuple[str, str | None]] = [("Power BI", "Databases")] + [(n, None) for n in _UNCATEGORISED]
    skills.append(("Foo Tool", None))
    facts = select_evidence(_candidate(skills), ())
    groups = facts.skill_groups
    assert groups[-1][0] == "Other"
    assert groups[-1][1] == ("Foo Tool",)
    for g, names in groups[:-1]:
        assert g != "Other"
        assert "Foo Tool" not in names


def test_skill_printed_once_per_normalised_name() -> None:
    groups = _groups([("SQL Server", None), ("sql server ", None), ("SQL  Server", None)])
    all_names = [n for names in groups.values() for n in names]
    assert all_names.count("SQL Server") == 1
    assert "sql server " not in all_names and "SQL  Server" not in all_names


@pytest.mark.parametrize(
    ("name", "group"),
    [
        ("sqlite", "Databases"),
        (".net", "Backend & APIs"),
        ("html", "Frontend"),
        ("css3", "Frontend"),
        ("nunit", "Testing"),
        ("github", "Cloud & DevOps"),
    ],
)
def test_d3_fallback_keys_never_fall_to_other(name: str, group: str) -> None:
    assert skill_group(name, None) == group


def test_ci_cd_direct_skill_group_is_cloud_and_devops() -> None:
    # F3: the held-out bench case swaps CI/CD for Docker (selection never scores CI/CD tokens),
    # so this direct assertion is the only pin for the CI/CD -> Cloud & DevOps grouping.
    assert skill_group("CI/CD", None) == "Cloud & DevOps"


def test_unmapped_category_falls_back_to_name_map() -> None:
    assert skill_group("MySQL", "Misc") == "Databases"
    assert normalise_skill_name("  SQL   Server ") == "sql server"
