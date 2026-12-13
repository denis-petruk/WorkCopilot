"""ensure_seeded upgrades an existing catalog in place and is idempotent (S26-05)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from job_automation.infrastructure.storage.skill_repo import SQLiteSkillRepository
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.skills.application.service import SkillCatalogService
from job_automation.skills.domain.models import CanonicalSkill, SkillRelation, normalize_skill_name
from job_automation.skills.domain.seed import SEED_RELATIONS, SEED_SKILLS

_OLD_IDS = {"sk-ml", "sk-py", "sk-fastapi", "sk-web-api", "sk-sql", "sk-sqlite", "sk-pg", "sk-docker"}


def _service(tmp_path: Path) -> tuple[SkillCatalogService, SQLiteSkillRepository]:
    database = SQLiteDatabase(tmp_path / "application.db")
    database.apply_migrations()
    repository = SQLiteSkillRepository(database)
    return SkillCatalogService(repository), repository


def _seed_old(repository: SQLiteSkillRepository) -> None:
    for skill in SEED_SKILLS:
        if skill.skill_id in _OLD_IDS:
            aliases = skill.aliases if skill.skill_id in {"sk-ml", "sk-pg"} else ()
            repository.upsert_skill(skill.model_copy(update={"aliases": aliases}))
    old_relations = (
        ("sk-fastapi", "sk-py", "implies"),
        ("sk-sqlite", "sk-sql", "implies"),
        ("sk-pg", "sk-sql", "implies"),
        ("sk-sqlite", "sk-pg", "related_to"),
    )
    repository.upsert_relations(
        tuple(
            SkillRelation(source_skill_id=s, target_skill_id=t, relation_type=r, source="seed")  # type: ignore[arg-type]
            for s, t, r in old_relations
        )
    )


def _snapshot(tmp_path: Path) -> tuple[list[tuple[str, str]], int]:
    with sqlite3.connect(tmp_path / "application.db") as connection:
        skills = connection.execute("SELECT normalized_name, aliases_json FROM skills ORDER BY 1").fetchall()
        relations = connection.execute("SELECT COUNT(*) FROM skill_relations").fetchone()[0]
    return skills, relations


def test_ensure_seeded_upgrades_old_catalog(tmp_path: Path) -> None:
    service, repository = _service(tmp_path)
    _seed_old(repository)
    catalog = service.ensure_seeded()
    names = [normalize_skill_name(skill.canonical_name) for skill in catalog.skills]
    assert len(names) == len(set(names))
    for seed in SEED_SKILLS:
        resolved = catalog.resolve_canonical(seed.canonical_name)
        assert resolved is not None
        for alias in seed.aliases:
            assert catalog.resolve_canonical(alias) == resolved
    sql_server = catalog.resolve_canonical("MS SQL")
    assert sql_server is not None and sql_server.canonical_name == "SQL Server"
    assert {skill.skill_id for skill in catalog.skills} >= _OLD_IDS
    assert len(catalog.relations) == len({r.model_dump_json() for r in catalog.relations})
    assert len(catalog.relations) >= len(SEED_RELATIONS)


def test_ensure_seeded_twice_is_noop(tmp_path: Path) -> None:
    service, repository = _service(tmp_path)
    _seed_old(repository)
    service.ensure_seeded()
    first = _snapshot(tmp_path)
    service.ensure_seeded()
    assert _snapshot(tmp_path) == first


def test_alias_conflict_with_existing_skill_skipped(tmp_path: Path) -> None:
    service, repository = _service(tmp_path)
    _seed_old(repository)
    repository.upsert_skill(CanonicalSkill(skill_id="human-mssql", canonical_name="MSSQL"))
    catalog = service.ensure_seeded()
    owner = catalog.resolve_canonical("MSSQL")
    assert owner is not None and owner.skill_id == "human-mssql"
    sql_server = catalog.resolve_canonical("SQL Server")
    assert sql_server is not None
    assert "MSSQL" not in sql_server.aliases
    assert "MS SQL" in sql_server.aliases
