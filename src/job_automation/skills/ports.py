"""Narrow Stage 2 ports and validated relation-proposal DTOs."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from pydantic import BaseModel, ConfigDict

from job_automation.skills.domain.models import (
    CanonicalSkill,
    NonBlank,
    SkillCatalog,
    SkillRelation,
    SkillRelationType,
)


class ProposedSkillRelation(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    source_skill: NonBlank
    target_skill: NonBlank
    relation_type: SkillRelationType


class SkillRelationProposalBatch(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    relations: tuple[ProposedSkillRelation, ...] = ()


class SkillRepository(Protocol):
    def load_catalog(self) -> SkillCatalog: ...

    def upsert_skill(self, skill: CanonicalSkill) -> None: ...

    def upsert_relations(self, relations: Sequence[SkillRelation]) -> None: ...


class SkillRelationProposalPort(Protocol):
    async def propose(self, skill_names: Sequence[str]) -> SkillRelationProposalBatch: ...
