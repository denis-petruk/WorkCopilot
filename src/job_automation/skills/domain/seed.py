"""Deterministic, industry-neutral seed catalog."""

from __future__ import annotations

from job_automation.skills.domain.models import (
    CanonicalSkill,
    SkillCatalog,
    SkillRelation,
    SkillRelationType,
    normalize_skill_name,
)

SEED_SKILLS: tuple[CanonicalSkill, ...] = (
    CanonicalSkill(skill_id="sk-ml", canonical_name="Machine Learning", aliases=("ML",)),
    CanonicalSkill(skill_id="sk-py", canonical_name="Python"),
    CanonicalSkill(skill_id="sk-fastapi", canonical_name="FastAPI"),
    CanonicalSkill(skill_id="sk-web-api", canonical_name="Backend Web APIs"),
    CanonicalSkill(skill_id="sk-sql", canonical_name="SQL"),
    CanonicalSkill(skill_id="sk-sqlite", canonical_name="SQLite"),
    CanonicalSkill(skill_id="sk-pg", canonical_name="PostgreSQL", aliases=("Postgres",)),
    CanonicalSkill(skill_id="sk-docker", canonical_name="Docker"),
    CanonicalSkill(
        skill_id="sk-sql-server",
        canonical_name="SQL Server",
        aliases=("MS SQL", "Microsoft SQL Server", "MSSQL"),
    ),
    CanonicalSkill(skill_id="sk-tsql", canonical_name="T-SQL", aliases=("TSQL", "Transact-SQL")),
    CanonicalSkill(skill_id="sk-ssms", canonical_name="SSMS", aliases=("SQL Server Management Studio",)),
    CanonicalSkill(skill_id="sk-azure-sql", canonical_name="Azure SQL", aliases=("Azure SQL Database",)),
    CanonicalSkill(skill_id="sk-unit-testing", canonical_name="unit testing", aliases=("unit tests",)),
    CanonicalSkill(skill_id="sk-xunit", canonical_name="xUnit"),
    CanonicalSkill(skill_id="sk-mstest", canonical_name="MSTest"),
    CanonicalSkill(skill_id="sk-pytest", canonical_name="pytest"),
    CanonicalSkill(skill_id="sk-junit", canonical_name="JUnit"),
    CanonicalSkill(skill_id="sk-tdd", canonical_name="TDD", aliases=("test-driven development",)),
    CanonicalSkill(skill_id="sk-html", canonical_name="HTML", aliases=("HTML5",)),
    CanonicalSkill(skill_id="sk-cicd", canonical_name="CI/CD", aliases=("CI/CD pipelines",)),
    CanonicalSkill(skill_id="sk-github-actions", canonical_name="GitHub Actions"),
    CanonicalSkill(skill_id="sk-rest", canonical_name="REST", aliases=("REST APIs", "RESTful APIs")),
)

_NEW_ROWS: tuple[tuple[str, str, SkillRelationType], ...] = (
    ("sk-tsql", "sk-sql", "implies"),
    ("sk-sql-server", "sk-sql", "implies"),
    ("sk-ssms", "sk-sql-server", "implies"),
    ("sk-xunit", "sk-unit-testing", "implies"),
    ("sk-mstest", "sk-unit-testing", "implies"),
    ("sk-pytest", "sk-unit-testing", "implies"),
    ("sk-junit", "sk-unit-testing", "implies"),
    ("sk-github-actions", "sk-cicd", "implies"),
    ("sk-azure-sql", "sk-sql-server", "related_to"),
)

SEED_RELATIONS: tuple[SkillRelation, ...] = (
    SkillRelation(
        source_skill_id="sk-fastapi",
        target_skill_id="sk-py",
        relation_type="implies",
        source="seed",
    ),
    SkillRelation(
        source_skill_id="sk-sqlite",
        target_skill_id="sk-sql",
        relation_type="implies",
        source="seed",
    ),
    SkillRelation(
        source_skill_id="sk-pg",
        target_skill_id="sk-sql",
        relation_type="implies",
        source="seed",
    ),
    SkillRelation(
        source_skill_id="sk-sqlite",
        target_skill_id="sk-pg",
        relation_type="related_to",
        source="seed",
    ),
    *(
        SkillRelation(source_skill_id=source, target_skill_id=target, relation_type=kind, source="seed")
        for source, target, kind in _NEW_ROWS
    ),
)


def build_seed_catalog() -> SkillCatalog:
    return SkillCatalog(skills=SEED_SKILLS, relations=SEED_RELATIONS)


def seed_upgrade_rows(
    existing: SkillCatalog, seed: SkillCatalog
) -> tuple[tuple[CanonicalSkill, ...], tuple[SkillRelation, ...]]:
    """Return only the skill and relation rows that bring ``existing`` up to ``seed``."""
    owner: dict[str, str] = {}
    by_name: dict[str, CanonicalSkill] = {}
    for skill in existing.skills:
        for name in (skill.canonical_name, *skill.aliases):
            owner.setdefault(normalize_skill_name(name), skill.skill_id)
            by_name.setdefault(normalize_skill_name(name), skill)
    used_ids = {skill.skill_id for skill in existing.skills}
    id_map: dict[str, str] = {}
    changed: list[CanonicalSkill] = []
    for wanted in seed.skills:
        match = by_name.get(normalize_skill_name(wanted.canonical_name))
        if match is None and wanted.skill_id in used_ids:
            continue
        base = match or CanonicalSkill(skill_id=wanted.skill_id, canonical_name=wanted.canonical_name)
        if match is None:
            owner[normalize_skill_name(base.canonical_name)] = base.skill_id
            used_ids.add(base.skill_id)
        aliases = list(base.aliases)
        for alias in wanted.aliases:
            key = normalize_skill_name(alias)
            if key in owner:
                continue
            owner[key] = base.skill_id
            aliases.append(alias)
        id_map[wanted.skill_id] = base.skill_id
        if match is None or len(aliases) != len(base.aliases):
            changed.append(base.model_copy(update={"aliases": tuple(aliases)}))
    known = {(r.source_skill_id, r.target_skill_id, r.relation_type) for r in existing.relations}
    relations: list[SkillRelation] = []
    for relation in seed.relations:
        source, target = id_map.get(relation.source_skill_id), id_map.get(relation.target_skill_id)
        if source is None or target is None or source == target:
            continue
        edge = (source, target, relation.relation_type)
        if edge in known:
            continue
        known.add(edge)
        relations.append(relation.model_copy(update={"source_skill_id": source, "target_skill_id": target}))
    return tuple(changed), tuple(relations)
