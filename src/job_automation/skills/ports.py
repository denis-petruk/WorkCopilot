"""The skill catalog's storage port."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from job_automation.skills.domain.models import (
    CanonicalSkill,
    SkillCatalog,
    SkillRelation,
)


class SkillRepository(Protocol):
    def load_catalog(self) -> SkillCatalog: ...

    def upsert_skill(self, skill: CanonicalSkill) -> None: ...

    def upsert_relations(self, relations: Sequence[SkillRelation]) -> None: ...
