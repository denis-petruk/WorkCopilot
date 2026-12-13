"""Skill cleaning at intake: section category rule and non-skill filter (S26-01, S26-02)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel

from job_automation.candidate.application.service import CandidateIntakeService
from job_automation.candidate.domain.models import Candidate
from job_automation.entrypoints.bootstrap import build_intake_container
from job_automation.entrypoints.config import AppSettings
from job_automation.shared.llm import LLMRequest, LLMResult, UsageSnapshot
from job_automation.skills.domain.models import SkillCatalog

_NOW = datetime(2026, 12, 5, 12, tzinfo=UTC)


class _Port:
    def __init__(self, payload: dict[str, object]) -> None:
        self.payload = payload

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        return LLMResult(
            request_id=request.request_id,
            parsed=schema.model_validate(self.payload),
            model_name="synthetic-extract",
            usage=UsageSnapshot(calls=1, prompt_tokens=10, completion_tokens=10),
        )


def _ingest(
    tmp_path: Path, cv: str, skills: list[dict[str, object]], education: list[object] | None = None
) -> Candidate:
    payload: dict[str, object] = {
        "complete": True, "first_name": "Mina", "middle_name": None, "location_country": None,
        "professional_summary": None, "last_name": "Example",
        "experience": [{"company": "Synthetic Studio", "title": "Engineer"}],
        "projects": [], "skills": skills, "education": education or [], "credentials": [],
        "languages": [], "interests": [], "links": [],
    }
    service = build_intake_container(
        AppSettings(app_data_root=tmp_path), llm_port=_Port(payload), clock=lambda: _NOW
    ).service
    candidate, _ = asyncio.run(service.ingest_and_extract_resume(raw_bytes=cv.encode(), filename="cv.txt"))
    return candidate


def _by_name(candidate: Candidate) -> dict[str, str | None]:
    return {s.name: s.source_category for s in candidate.skills}


def test_section_category_on_model_listed_skills(tmp_path: Path) -> None:  # S26-01
    cv = "Mina Example\nSkills\nDatabases: SQL Server, T-SQL\nTesting: xUnit\n"
    got = _ingest(tmp_path, cv, [
        {"name": "SQL Server", "source_category": "Misc"}, {"name": "xUnit", "source_category": "Misc"},
    ])
    names = [s.name for s in got.skills]
    assert names.count("SQL Server") == 1 and names.count("xUnit") == 1
    cats = _by_name(got)
    assert cats["SQL Server"] == "Databases" and cats["xUnit"] == "Testing" and cats["T-SQL"] == "Databases"


def test_skill_outside_section_keeps_model_category(tmp_path: Path) -> None:  # S26-01
    cv = "Mina Example\nSkills\nDatabases: SQL Server\n"
    got = _ingest(tmp_path, cv, [{"name": "Docker", "source_category": "Tools"}])
    assert _by_name(got)["Docker"] == "Tools"


def test_non_skills_not_stored(tmp_path: Path) -> None:  # S26-02
    cv = "Mina Example\nSkills\nTools: Skills, Task.WhenAll, IHttpClientFactory, DTOs, Visual Studio (debugging)\n"
    got = _ingest(
        tmp_path, cv, [{"name": "Task.WhenAll"}, {"name": "IHttpClientFactory"}],
        education=[{"institution": "Uni", "coursework": ["Web Development", "Data Analysis (Python)"]}],
    )
    names = set(_by_name(got))
    for bad in ("Skills", "Task.WhenAll", "IHttpClientFactory", "DTOs", "debugging", "Web Development",
                "Data Analysis (Python)"):
        assert bad not in names
    assert "Visual Studio" in names


def test_parenthetical_frameworks_and_dotted_names_kept(tmp_path: Path) -> None:  # S26-02
    cv = "Mina Example\nSkills\nStack: Python (Django, Flask), .NET, ASP.NET Core, Node.js\n"
    got = _ingest(tmp_path, cv, [])
    assert {"Python", "Django", "Flask", ".NET", "ASP.NET Core", "Node.js"} <= set(_by_name(got))


def test_equivalent_spellings_stored_once_with_union_ids(tmp_path: Path) -> None:  # S26-03 (normalisation half)
    cv = "Mina Example\nSkills\nDatabases: SQL Server\n"
    got = _ingest(tmp_path, cv, [{"name": "sql server"}, {"name": "SQL Server"}])
    assert [s.name for s in got.skills].count("SQL Server") == 1
    assert len([s for s in got.skills if s.name.casefold() == "sql server"]) == 1


def test_related_only_names_not_merged() -> None:  # S26-03 (failure: related_to never joins keys)
    from job_automation.candidate.domain.extraction import map_extracted_resume_indexed
    from job_automation.candidate.domain.intake import ExtractedResume
    from job_automation.skills.application.catalog_names import CatalogSkillNames
    from job_automation.skills.domain.models import CanonicalSkill, SkillCatalog, SkillRelation

    catalog = SkillCatalog(
        skills=(
            CanonicalSkill(skill_id="sk-mssql", canonical_name="SQL Server", aliases=("MSSQL",)),
            CanonicalSkill(skill_id="sk-azsql", canonical_name="Azure SQL"),
        ),
        relations=(
            SkillRelation(
                source_skill_id="sk-azsql", target_skill_id="sk-mssql", relation_type="related_to", source="seed"
            ),
        ),
    )
    payload = ExtractedResume.model_validate({
        "first_name": "Mina", "middle_name": None, "location_country": None, "professional_summary": None,
        "last_name": "Example", "experience": [{"company": "Synthetic Studio", "title": "Engineer"}],
        "projects": [],
        "skills": [{"name": "Azure SQL"}, {"name": "SQL Server"}, {"name": "MSSQL"}],
        "education": [], "credentials": [], "languages": [], "interests": [], "links": [],
    })
    candidate, _, _ = map_extracted_resume_indexed(payload, names=CatalogSkillNames(catalog))
    assert sorted(s.name for s in candidate.skills) == ["Azure SQL", "SQL Server"]


def _alias_catalog() -> SkillCatalog:
    from job_automation.skills.domain.models import CanonicalSkill, SkillCatalog

    return SkillCatalog(
        skills=(
            CanonicalSkill(skill_id="sk-rest", canonical_name="REST", aliases=("REST APIs",)),
            CanonicalSkill(skill_id="sk-tdd", canonical_name="TDD", aliases=("test-driven development",)),
            CanonicalSkill(skill_id="sk-cicd", canonical_name="CI/CD", aliases=("CI/CD pipelines",)),
        ),
    )


def _catalog_service(
    tmp_path: Path,
    skills: list[dict[str, object]],
    experience: list[dict[str, object]],
    catalog: SkillCatalog | None = None,
) -> CandidateIntakeService:
    from job_automation.skills.application.catalog_names import CatalogSkillNames

    payload: dict[str, object] = {
        "complete": True, "first_name": "Mina", "middle_name": None, "location_country": None,
        "professional_summary": None, "last_name": "Example", "experience": experience,
        "projects": [], "skills": skills, "education": [], "credentials": [],
        "languages": [], "interests": [], "links": [],
    }
    base = build_intake_container(
        AppSettings(app_data_root=tmp_path), llm_port=_Port(payload), clock=lambda: _NOW
    ).service
    catalog_used = catalog if catalog is not None else _alias_catalog()
    return CandidateIntakeService(
        decoder=base._decoder, artifact_store=base._artifacts, extractor=base._extractor,
        repository=base._repository, clock=lambda: _NOW,
        skill_names=lambda: CatalogSkillNames(catalog_used),
    )


def test_equivalent_names_stored_once_with_union_ids(tmp_path: Path) -> None:  # S26-03
    cv = "Mina Example\nSkills\nBackend: REST, TDD, CI/CD\n"
    service = _catalog_service(
        tmp_path,
        [{"name": "REST"}, {"name": "REST APIs"}, {"name": "TDD"}, {"name": "test-driven development"},
         {"name": "CI/CD"}, {"name": "CI/CD pipelines"}],
        [
            {"company": "Synthetic Studio", "title": "Engineer", "skills": ["REST"]},
            {"company": "Other Studio", "title": "Developer", "skills": ["REST APIs"]},
        ],
    )
    got, _ = asyncio.run(service.ingest_and_extract_resume(raw_bytes=cv.encode(), filename="cv.txt"))
    names = [s.name for s in got.skills]
    for kept, dropped in (("REST", "REST APIs"), ("TDD", "test-driven development"), ("CI/CD", "CI/CD pipelines")):
        assert names.count(kept) == 1 and dropped not in names
    positions = [p.position_id for employer in got.employment for p in employer.positions]
    rest = next(s for s in got.skills if s.name == "REST")
    assert len(positions) == 2 and rest.position_ids == positions  # ordered union of e1 and e2


def test_reload_collapses_stored_duplicates(tmp_path: Path) -> None:  # S26-03
    from job_automation.candidate.application.service import CandidateIntakeService
    from job_automation.skills.application.catalog_names import CatalogSkillNames

    cv = "Mina Example\nSkills\nBackend: REST\n"
    plain = _catalog_service(tmp_path, [{"name": "REST"}, {"name": "REST APIs"}], [])
    plain._skill_names = lambda: __import__(
        "job_automation.candidate.domain.skill_names", fromlist=["PlainSkillNames"]
    ).PlainSkillNames()
    first, _ = asyncio.run(plain.ingest_and_extract_resume(raw_bytes=cv.encode(), filename="cv.txt"))
    assert {"REST", "REST APIs"} <= {s.name for s in first.skills}
    catalog = _alias_catalog()
    again = CandidateIntakeService(
        decoder=plain._decoder, artifact_store=plain._artifacts, extractor=plain._extractor,
        repository=plain._repository, clock=lambda: _NOW,
        skill_names=lambda: CatalogSkillNames(catalog),
    )
    second, _ = asyncio.run(
        again.ingest_and_extract_resume(
            raw_bytes=(cv + "\n").encode(), filename="cv.txt", expected_revision=first.revision
        )
    )
    assert [s.name for s in second.skills].count("REST") == 1
    assert "REST APIs" not in {s.name for s in second.skills}
    assert second.revision == first.revision + 1


def test_catalog_known_lowercase_detail_kept(tmp_path: Path) -> None:  # S26-02 (catalog bypass reaches production)
    from job_automation.skills.domain.models import CanonicalSkill, SkillCatalog

    cv = "Mina Example\nSkills\nLanguages: Python (pytest)\n"
    catalog = SkillCatalog(skills=(CanonicalSkill(skill_id="sk-pytest", canonical_name="pytest"),))
    service = _catalog_service(tmp_path, [{"name": "Python"}], [], catalog=catalog)
    got, _ = asyncio.run(service.ingest_and_extract_resume(raw_bytes=cv.encode(), filename="cv.txt"))
    assert "pytest" in {s.name for s in got.skills}


def test_confirmed_skill_survives_reload_filter() -> None:  # S26-02 / D6 (confirmed exemption, failure path)
    from job_automation.candidate.domain.extraction import clean_candidate_skills
    from job_automation.candidate.domain.skill_names import PlainSkillNames
    from job_automation.skills.domain.models import CandidateSkill

    skill = CandidateSkill(candidate_skill_id="csk-dtos", name="DTOs")
    kept = clean_candidate_skills([skill], names=PlainSkillNames(), confirmed=frozenset({"skill:csk-dtos.name"}))
    assert [s.name for s in kept] == ["DTOs"]
    assert clean_candidate_skills([skill], names=PlainSkillNames()) == []


def test_reload_keeps_section_spelling_and_category_with_reversed_stored_order() -> None:  # S26-03 / D1, D5
    from job_automation.candidate.domain.extraction import clean_candidate_skills, match_text
    from job_automation.candidate.domain.skill_names import PlainSkillNames
    from job_automation.skills.application.catalog_names import CatalogSkillNames
    from job_automation.skills.domain.models import CandidateSkill

    stored = [
        CandidateSkill(candidate_skill_id="csk-a", name="REST APIs", position_ids=["pos-1"]),
        CandidateSkill(candidate_skill_id="csk-b", name="REST", project_ids=["proj-1"]),
    ]
    section = {match_text("REST"): ("REST", "Backend")}
    kept = clean_candidate_skills(stored, names=CatalogSkillNames(_alias_catalog()), section=section)
    assert len(kept) == 1
    assert kept[0].name == "REST" and kept[0].source_category == "Backend"
    assert kept[0].position_ids == ["pos-1"] and kept[0].project_ids == ["proj-1"]
    plain = clean_candidate_skills(stored, names=PlainSkillNames(), section=section)  # no join without the catalog
    assert next(s.source_category for s in plain if s.name == "REST") == "Backend"


def test_reload_with_pending_duplicate_skill_review_keeps_commit_valid(tmp_path: Path) -> None:  # S26-03 / G4 CAS
    from job_automation.skills.domain.models import CandidateSkill

    cv = "Mina Example\nSkills\nBackend: REST\n"
    service = _catalog_service(tmp_path, [{"name": "REST"}], [])
    first, review = asyncio.run(service.ingest_and_extract_resume(raw_bytes=cv.encode(), filename="cv.txt"))
    duplicate = CandidateSkill(candidate_skill_id="csk-dup", name="rest")
    seeded = service._repository.save_review_update(
        candidate=first.model_copy(update={"skills": [*first.skills, duplicate]}),
        review=review,
        expected_revision=first.revision,
    )
    # The second copy is a stored duplicate; the reload raises a pending skill ambiguity that references both ids.
    again, _ = asyncio.run(
        service.ingest_and_extract_resume(
            raw_bytes=(cv + "\n").encode(), filename="cv.txt", expected_revision=seeded.revision
        )
    )
    assert [s.name.casefold() for s in again.skills].count("rest") == 1
    _, pending = service.get_active_state() or (None, None)
    skill_ids = {s.candidate_skill_id for s in again.skills}
    for item in pending.ambiguities if pending is not None else ():
        if item.entity_kind == "skill":
            assert set(item.candidate_entity_ids) <= skill_ids
