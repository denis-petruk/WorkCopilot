"""The shipped catalog: size, lookups, ambiguous names, upgrade of a stored catalog, unread requirement lines."""

from __future__ import annotations

from pathlib import Path

import pytest

from job_automation.infrastructure.storage.skill_repo import SQLiteSkillRepository
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.jobs.domain.models import JobModel, SkillReq
from job_automation.jobs.domain.policies import match_job, supports_name
from job_automation.skills.application.service import SkillCatalogService
from job_automation.skills.domain.models import CanonicalSkill, SkillRelation, normalize_skill_name
from job_automation.skills.domain.seed import build_seed_catalog


def test_short_names_resolve_to_their_catalog_skill() -> None:
    catalog = build_seed_catalog()
    for name, canonical in (("LLMs", "Large Language Models"), ("k8s", "Kubernetes"), ("sklearn", "scikit-learn"),
                            ("Postgres", "PostgreSQL"), ("MCP", "Model Context Protocol"),
                            ("RAG", "Retrieval-Augmented Generation")):
        found = catalog.resolve_canonical(name)
        assert found is not None and found.canonical_name == canonical


@pytest.mark.parametrize(
    ("name", "line"),
    [
        ("Go", "Python, Go, or Java"), ("Go", "services written in Go."), ("R", "Proficiency in Python or R."),
        ("C", "Strong C/C++ skills"), ("Spark", "Spark and Airflow"), ("Swift", "Kotlin, Swift"),
        ("Express", "Node.js, Express, MongoDB"), ("REST", "REST and GraphQL"), ("Excel", "Advanced Excel skills"),
        ("Lean", "Lean Six Sigma"), ("Spring", "Java and Spring."), ("Vector Databases", "a vector database"),
        ("Java", "Java."), (".NET", "C# and .NET"),
    ],
)  # fmt: skip
def test_ambiguous_names_match_the_skill(name: str, line: str) -> None:
    assert supports_name(line, name)


@pytest.mark.parametrize(
    ("name", "line"),
    [
        ("Go", "Go above and beyond"), ("Go", "own the go-to-market plan"), ("Go", "Go to conferences"),
        ("R", "our R&D team"), ("C", "a Series C company"), ("Spark", "ideas that spark joy"),
        ("Swift", "swift resolution of issues"), ("Express", "express your ideas"), ("REST", "the rest of the team"),
        ("Excel", "You excel in ambiguity"), ("Excel", "Excel at communication"), ("Lean", "a lean, fast team"),
        ("Spring", "Spring 2027 internship"), ("React", "react quickly to change"), ("Java", "JavaScript"),
        (".NET", "net-new relationships"),
        ("Machine Learning", "our machine is learning"), ("Unit Testing", "testing each unit"),
    ],
)  # fmt: skip
def test_ordinary_words_are_not_skills(name: str, line: str) -> None:
    assert not supports_name(line, name)


def test_no_shipped_name_or_alias_belongs_to_two_skills() -> None:
    names = [normalize_skill_name(n) for s in build_seed_catalog().skills for n in (s.canonical_name, *s.aliases)]
    assert len(names) == len(set(names))


def test_a_stored_old_catalog_gets_the_new_skills_and_survives_a_conflicting_relation(tmp_path: Path) -> None:
    database = SQLiteDatabase(tmp_path / "application.db")
    database.apply_migrations()
    repository = SQLiteSkillRepository(database)
    repository.upsert_skill(CanonicalSkill(skill_id="sk-py", canonical_name="Python"))
    repository.upsert_skill(CanonicalSkill(skill_id="sk-docker", canonical_name="Docker"))
    repository.upsert_skill(CanonicalSkill(skill_id="mine", canonical_name="Containerization"))
    # The reverse of a shipped edge, as an older enrichment could have stored it.
    repository.upsert_relations(
        [SkillRelation(source_skill_id="mine", target_skill_id="sk-docker", relation_type="implies", source="human")]
    )
    upgraded = SkillCatalogService(repository).ensure_seeded()
    assert upgraded.resolve_canonical("LangGraph") is not None
    assert len(upgraded.skills) == len(build_seed_catalog().skills)


def _required(*names: str) -> tuple[SkillReq, ...]:
    return tuple(SkillReq(name=name) for name in names)


def _holds_python() -> tuple[object, tuple[()]]:
    return (lambda q: q.name == "Python"), ()


def test_a_requirement_line_naming_no_skill_is_not_covered() -> None:
    model = JobModel(required_skills=_required("Python"), requirements=("Python", "Experience with Snowpark"))
    result = match_job(model, _holds_python())  # type: ignore[arg-type]  # evidence stub
    assert result.coverage == 0.5 and result.reason == "skills_below_60"
    assert [m.label for m in result.missing] == ["could not check: Experience with Snowpark"]


def test_other_unread_lines_keep_coverage_below_one_and_are_reported() -> None:
    lines = ("Python", "Excellent communication skills", "Nice to have:", "Experience with Snowpark")
    model = JobModel(required_skills=_required("Python"), requirements=lines)
    result = match_job(model, _holds_python())  # type: ignore[arg-type]  # evidence stub
    assert result.route == "proceed" and 0.9 < result.coverage < 1.0
    assert result.detail == "could not check: Excellent communication skills"


def test_years_degree_and_authorisation_lines_are_checked_elsewhere() -> None:
    lines = ("Python", "3+ years of software development experience", "Bachelor's degree in CS",
             "Must be authorized to work in Canada")  # fmt: skip
    result = match_job(JobModel(required_skills=_required("Python"), requirements=lines), _holds_python())  # type: ignore[arg-type]  # evidence stub
    assert result.coverage == 1.0 and result.detail == ""
