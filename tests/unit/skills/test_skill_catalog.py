"""Skill catalog invariants, seeding, enrichment and SQLite round-trip."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path

import pytest

from job_automation.candidate.domain.models import Candidate, Education, Employment, Position
from job_automation.infrastructure.storage.skill_repo import SQLiteSkillRepository
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.shared.errors import SkillCatalogInvariantError
from job_automation.skills.application.service import SkillCatalogService
from job_automation.skills.domain.models import (
    CandidateSkill,
    CanonicalSkill,
    SkillCatalog,
    SkillRelation,
    SkillRelationType,
    normalize_skill_name,
)
from job_automation.skills.domain.seed import SEED_RELATIONS, SEED_SKILLS, build_seed_catalog
from job_automation.skills.ports import ProposedSkillRelation, SkillRelationProposalBatch


def _relation(source: str, target: str, kind: SkillRelationType = "implies") -> SkillRelation:
    return SkillRelation(source_skill_id=source, target_skill_id=target, relation_type=kind, source="human")


class _MemorySkillRepository:
    def __init__(self) -> None:
        self._skills: dict[str, CanonicalSkill] = {}
        self._relations: list[SkillRelation] = []

    def load_catalog(self) -> SkillCatalog:
        return SkillCatalog(
            skills=tuple(self._skills[key] for key in sorted(self._skills)),
            relations=tuple(self._relations),
        )

    def upsert_skill(self, skill: CanonicalSkill) -> None:
        self._skills[skill.skill_id] = skill

    def upsert_relations(self, relations: Sequence[SkillRelation]) -> None:
        self._relations.extend(relations)


class _Proposer:
    def __init__(self, batch: SkillRelationProposalBatch) -> None:
        self.batch = batch
        self.calls: list[Sequence[str]] = []

    async def propose(self, skill_names: Sequence[str]) -> SkillRelationProposalBatch:
        self.calls.append(skill_names)
        return self.batch


def test_normalize_skill_name_is_case_and_whitespace_insensitive() -> None:
    assert normalize_skill_name("  Backend   Web APIs. ") == "backend web apis"
    assert normalize_skill_name("C++") == "c++"
    assert normalize_skill_name("  ") == ""


def test_seed_catalog_is_valid_and_resolves_aliases() -> None:
    catalog = build_seed_catalog()
    assert {skill.skill_id for skill in catalog.skills} == {skill.skill_id for skill in SEED_SKILLS}
    assert len(catalog.relations) == len(SEED_RELATIONS)
    machine_learning = catalog.resolve_canonical("ml")
    assert machine_learning is not None and machine_learning.skill_id == "sk-ml"
    postgres = catalog.resolve_canonical("postgres")
    assert postgres is not None and postgres.skill_id == "sk-pg"
    assert catalog.resolve_canonical("Rust") is None
    assert catalog.resolve_canonical("   ") is None


def test_catalog_computes_descendants_and_neighbors() -> None:
    catalog = build_seed_catalog()
    assert catalog.implying_descendants("sk-sql") == frozenset({"sk-sqlite", "sk-pg"})
    assert catalog.related_neighbors("sk-sqlite") == frozenset({"sk-pg"})
    assert catalog.equivalent_component("sk-py") == frozenset({"sk-py"})
    assert catalog.implying_descendants("sk-web-api") == frozenset()
    enriched = SkillCatalog(
        skills=catalog.skills,
        relations=(
            *catalog.relations,
            SkillRelation(
                source_skill_id="sk-fastapi",
                target_skill_id="sk-web-api",
                relation_type="implies",
                source="llm_validated",
            ),
        ),
    )
    assert enriched.implying_descendants("sk-web-api") == frozenset({"sk-fastapi"})


def test_catalog_rejects_duplicate_names_and_aliases() -> None:
    with pytest.raises(SkillCatalogInvariantError, match="duplicate_alias"):
        CanonicalSkill(skill_id="sk-a", canonical_name="Alpha", aliases=("One", "one"))
    with pytest.raises(SkillCatalogInvariantError, match="alias_equals_name"):
        CanonicalSkill(skill_id="sk-a", canonical_name="Alpha", aliases=("alpha",))
    with pytest.raises(SkillCatalogInvariantError, match="duplicate_name"):
        SkillCatalog(
            skills=(
                CanonicalSkill(skill_id="sk-a", canonical_name="Alpha"),
                CanonicalSkill(skill_id="sk-b", canonical_name="Beta", aliases=("ALPHA",)),
            )
        )


def test_catalog_rejects_invalid_relations_and_cycles() -> None:
    skills = (
        CanonicalSkill(skill_id="sk-a", canonical_name="Alpha"),
        CanonicalSkill(skill_id="sk-b", canonical_name="Beta"),
        CanonicalSkill(skill_id="sk-c", canonical_name="Gamma"),
        CanonicalSkill(skill_id="sk-d", canonical_name="Delta"),
    )
    with pytest.raises(SkillCatalogInvariantError, match="self_loop"):
        SkillRelation(source_skill_id="sk-a", target_skill_id="sk-a", relation_type="related_to", source="seed")
    with pytest.raises(SkillCatalogInvariantError, match="unknown_relation_endpoint"):
        SkillCatalog(skills=skills, relations=(_relation("sk-a", "sk-missing"),))
    with pytest.raises(SkillCatalogInvariantError, match="cycle_detected"):
        SkillCatalog(skills=skills, relations=(_relation("sk-a", "sk-b"), _relation("sk-b", "sk-a")))
    with pytest.raises(SkillCatalogInvariantError, match="duplicate_relation"):
        SkillCatalog(skills=skills, relations=(_relation("sk-a", "sk-b"), _relation("sk-a", "sk-b")))

    valid_eq = SkillCatalog(skills=skills, relations=(_relation("sk-a", "sk-b", "equivalent_to"),))
    assert valid_eq.equivalent_component("sk-a") == frozenset({"sk-a", "sk-b"})
    assert valid_eq.equivalent_component("sk-b") == frozenset({"sk-a", "sk-b"})

    with pytest.raises(SkillCatalogInvariantError, match="cycle_detected"):
        SkillCatalog(
            skills=skills,
            relations=(
                _relation("sk-a", "sk-b", "equivalent_to"),
                _relation("sk-b", "sk-a", "equivalent_to"),
            ),
        )
    with pytest.raises(SkillCatalogInvariantError, match="cycle_detected"):
        SkillCatalog(
            skills=skills,
            relations=(
                _relation("sk-a", "sk-b", "equivalent_to"),
                _relation("sk-b", "sk-c", "equivalent_to"),
                _relation("sk-c", "sk-a", "equivalent_to"),
            ),
        )
    with pytest.raises(SkillCatalogInvariantError, match="cycle_detected"):
        SkillCatalog(
            skills=skills,
            relations=(
                _relation("sk-a", "sk-b", "equivalent_to"),
                _relation("sk-a", "sk-b", "implies"),
            ),
        )
    with pytest.raises(SkillCatalogInvariantError, match="cycle_detected"):
        SkillCatalog(
            skills=skills,
            relations=(
                _relation("sk-a", "sk-b", "equivalent_to"),
                _relation("sk-b", "sk-a", "implies"),
            ),
        )
    with pytest.raises(SkillCatalogInvariantError, match="cycle_detected"):
        SkillCatalog(
            skills=skills,
            relations=(
                _relation("sk-a", "sk-b", "equivalent_to"),
                _relation("sk-c", "sk-d", "equivalent_to"),
                _relation("sk-a", "sk-c", "implies"),
                _relation("sk-d", "sk-b", "implies"),
            ),
        )


def test_ensure_seeded_is_idempotent_and_preserves_catalog() -> None:
    service = SkillCatalogService(_MemorySkillRepository())
    first = service.ensure_seeded()
    second = service.ensure_seeded()
    assert first == second
    assert len(second.skills) == len(SEED_SKILLS)
    assert len(second.relations) == len(SEED_RELATIONS)


def test_ensure_seeded_repairs_a_partial_catalog() -> None:
    repo = _MemorySkillRepository()
    repo.upsert_skill(CanonicalSkill(skill_id="sk-py", canonical_name="Python"))
    catalog = SkillCatalogService(repo).ensure_seeded()
    assert len(catalog.skills) == len(SEED_SKILLS)
    assert len(catalog.relations) == len(SEED_RELATIONS)


def test_add_skill_rejects_duplicate_id_and_relation_unknown_name() -> None:
    service = SkillCatalogService(_MemorySkillRepository())
    service.ensure_seeded()
    with pytest.raises(SkillCatalogInvariantError, match="duplicate_skill_id"):
        service.add_skill(CanonicalSkill(skill_id="sk-py", canonical_name="Python"))
    with pytest.raises(SkillCatalogInvariantError, match="unknown_skill_name"):
        service.add_relation("Rust", "Python", "related_to")
    catalog = service.add_relation("PostgreSQL", "SQLite", "related_to", source="human")
    assert any(
        relation.relation_type == "related_to"
        and relation.source_skill_id == "sk-pg"
        and relation.target_skill_id == "sk-sqlite"
        for relation in catalog.relations
    )


def test_add_relation_rejects_cycles_duplicates_and_unknown_skills() -> None:
    service = SkillCatalogService(_MemorySkillRepository())
    service.ensure_seeded()
    before = service.catalog()

    with pytest.raises(SkillCatalogInvariantError, match="cycle_detected"):
        service.add_relation("SQL", "SQLite", "implies")
    with pytest.raises(SkillCatalogInvariantError, match="duplicate_relation"):
        service.add_relation("SQLite", "SQL", "implies")
    with pytest.raises(SkillCatalogInvariantError, match="unknown_skill_name"):
        service.add_relation("sk-missing", "Python", "related_to")
    with pytest.raises(SkillCatalogInvariantError, match="self_loop"):
        service.add_relation("Python", "Python", "implies")
    assert service.catalog() == before

    updated = service.add_relation("PostgreSQL", "SQLite", "related_to", source="human")
    assert any(
        relation.source_skill_id == "sk-pg"
        and relation.target_skill_id == "sk-sqlite"
        and relation.relation_type == "related_to"
        and relation.source == "human"
        for relation in updated.relations
    )


def test_enrich_validates_proposals_and_never_touches_candidate() -> None:
    proposer = _Proposer(
        SkillRelationProposalBatch(
            relations=(
                ProposedSkillRelation(
                    source_skill="Docker", target_skill="Backend Web APIs", relation_type="related_to"
                ),
                ProposedSkillRelation(source_skill="SQL", target_skill="SQLite", relation_type="implies"),
                ProposedSkillRelation(source_skill="SQLite", target_skill="SQL", relation_type="implies"),
                ProposedSkillRelation(source_skill="Rust", target_skill="Python", relation_type="implies"),
                ProposedSkillRelation(source_skill="Python", target_skill="Python", relation_type="implies"),
            )
        )
    )
    service = SkillCatalogService(_MemorySkillRepository(), proposer=proposer)
    service.ensure_seeded()
    candidate = Candidate(
        candidate_id="cand-1",
        employment=[
            Employment(
                employment_id="emp-1",
                company="Harbor Tools",
                positions=[
                    Position(
                        position_id="pos-1",
                        title="Developer",
                        start_date="2024-02",
                        end_date="2024-05",
                        is_current=False,
                    )
                ],
            )
        ],
        skills=[CandidateSkill(candidate_skill_id="csk-1", name="Python", position_ids=["pos-1"])],
        education=[Education(education_id="edu-1", institution="Harbor College")],
    )
    before = candidate.model_copy(deep=True)
    enriched = asyncio.run(service.enrich(["Python", "Docker"]))
    assert proposer.calls == [["Python", "Docker"]]
    assert candidate == before
    docker_web = [
        relation
        for relation in enriched.relations
        if relation.source_skill_id == "sk-docker"
        and relation.target_skill_id == "sk-web-api"
        and relation.relation_type == "related_to"
    ]
    assert len(docker_web) == 1 and docker_web[0].source == "llm_validated"
    assert all(
        not (relation.source_skill_id == "sk-py" and relation.target_skill_id == "sk-py")
        for relation in enriched.relations
    )


def test_enrich_without_proposer_returns_catalog() -> None:
    service = SkillCatalogService(_MemorySkillRepository())
    service.ensure_seeded()
    catalog = asyncio.run(service.enrich(["Python", "SQLite"]))
    assert catalog == service.catalog()


def test_sqlite_skill_repository_round_trips(tmp_path: Path) -> None:
    database = SQLiteDatabase(tmp_path / "application.db")
    assert database.apply_migrations() == (1, 2, 3, 4, 5)
    repository = SQLiteSkillRepository(database)
    repository.upsert_skill(CanonicalSkill(skill_id="sk-py", canonical_name="Python", aliases=("Py",)))
    repository.upsert_skill(CanonicalSkill(skill_id="sk-api", canonical_name="Backend Web APIs"))
    repository.upsert_relations((_relation("sk-py", "sk-api", "related_to"),))
    catalog = repository.load_catalog()
    assert catalog.skills == (
        CanonicalSkill(skill_id="sk-api", canonical_name="Backend Web APIs"),
        CanonicalSkill(skill_id="sk-py", canonical_name="Python", aliases=("Py",)),
    )
    assert catalog.relations == (_relation("sk-py", "sk-api", "related_to"),)
