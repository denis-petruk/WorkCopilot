"""Deterministic, industry-neutral seed catalog."""

from __future__ import annotations

from job_automation.skills.domain.models import CanonicalSkill, SkillCatalog, SkillRelation

SEED_SKILLS: tuple[CanonicalSkill, ...] = (
    CanonicalSkill(skill_id="sk-ml", canonical_name="Machine Learning", aliases=("ML",)),
    CanonicalSkill(skill_id="sk-py", canonical_name="Python"),
    CanonicalSkill(skill_id="sk-fastapi", canonical_name="FastAPI"),
    CanonicalSkill(skill_id="sk-web-api", canonical_name="Backend Web APIs"),
    CanonicalSkill(skill_id="sk-sql", canonical_name="SQL"),
    CanonicalSkill(skill_id="sk-sqlite", canonical_name="SQLite"),
    CanonicalSkill(skill_id="sk-pg", canonical_name="PostgreSQL", aliases=("Postgres",)),
    CanonicalSkill(skill_id="sk-docker", canonical_name="Docker"),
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
)


def build_seed_catalog() -> SkillCatalog:
    return SkillCatalog(skills=SEED_SKILLS, relations=SEED_RELATIONS)
