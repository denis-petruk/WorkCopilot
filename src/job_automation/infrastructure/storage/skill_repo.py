"""SQLite persistence for the canonical skill catalog and its relation DAG."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import cast

from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.skills.domain.models import (
    CanonicalSkill,
    SkillCatalog,
    SkillRelation,
    SkillRelationSource,
    SkillRelationType,
    normalize_skill_name,
)


def _stamp() -> str:
    return datetime.now(UTC).isoformat()


class SQLiteSkillRepository:
    def __init__(self, database: SQLiteDatabase) -> None:
        self._database = database

    def load_catalog(self) -> SkillCatalog:
        with self._database.transaction(write=False) as connection:
            skills = [
                CanonicalSkill(
                    skill_id=row["skill_id"],
                    canonical_name=row["canonical_name"],
                    aliases=tuple(cast(list[str], json.loads(row["aliases_json"]))),
                )
                for row in connection.execute("SELECT * FROM skills ORDER BY skill_id")
            ]
            relations = [
                SkillRelation(
                    source_skill_id=row["source_skill_id"],
                    target_skill_id=row["target_skill_id"],
                    relation_type=cast(SkillRelationType, row["relation_type"]),
                    source=cast(SkillRelationSource, row["source"]),
                )
                for row in connection.execute(
                    "SELECT * FROM skill_relations ORDER BY source_skill_id, target_skill_id, relation_type"
                )
            ]
        return SkillCatalog(skills=tuple(skills), relations=tuple(relations))

    def upsert_skill(self, skill: CanonicalSkill) -> None:
        stamp = _stamp()
        with self._database.transaction() as connection:
            connection.execute(
                "INSERT INTO skills (skill_id, canonical_name, normalized_name, aliases_json, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(skill_id) DO UPDATE SET canonical_name = excluded.canonical_name, "
                "normalized_name = excluded.normalized_name, aliases_json = excluded.aliases_json, "
                "updated_at = excluded.updated_at",
                (
                    skill.skill_id,
                    skill.canonical_name,
                    normalize_skill_name(skill.canonical_name),
                    json.dumps(list(skill.aliases), ensure_ascii=False),
                    stamp,
                    stamp,
                ),
            )

    def upsert_relations(self, relations: Sequence[SkillRelation]) -> None:
        stamp = _stamp()
        with self._database.transaction() as connection:
            for relation in relations:
                connection.execute(
                    "INSERT OR IGNORE INTO skill_relations "
                    "(source_skill_id, target_skill_id, relation_type, source, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (
                        relation.source_skill_id,
                        relation.target_skill_id,
                        relation.relation_type,
                        relation.source,
                        stamp,
                    ),
                )
