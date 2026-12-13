"""Idempotent skill catalog seeding, validated enrichment and read-only resolution."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from job_automation.candidate.domain.models import Candidate
from job_automation.shared.errors import SkillCatalogInvariantError
from job_automation.skills.domain.models import (
    CanonicalSkill,
    SkillCatalog,
    SkillRelation,
    SkillRelationSource,
    SkillRelationType,
)
from job_automation.skills.domain.resolver import SkillQualificationResult, resolve_skill_qualifications
from job_automation.skills.domain.seed import build_seed_catalog
from job_automation.skills.ports import SkillRelationProposalPort, SkillRepository


class SkillCatalogService:
    """Own catalog writes; never mutate Candidate facts."""

    def __init__(
        self,
        repository: SkillRepository,
        *,
        proposer: SkillRelationProposalPort | None = None,
    ) -> None:
        self._repository = repository
        self._proposer = proposer

    def catalog(self) -> SkillCatalog:
        return self._repository.load_catalog()

    def ensure_seeded(self) -> SkillCatalog:
        """Repair a partial seed so a crash between writes self-heals."""
        catalog = self.catalog()
        seed = build_seed_catalog()
        known_skills = {skill.skill_id for skill in catalog.skills}
        for skill in seed.skills:
            if skill.skill_id not in known_skills:
                self._repository.upsert_skill(skill)
        known_relations = {
            (relation.source_skill_id, relation.target_skill_id, relation.relation_type)
            for relation in catalog.relations
        }
        missing = [
            relation
            for relation in seed.relations
            if (relation.source_skill_id, relation.target_skill_id, relation.relation_type) not in known_relations
        ]
        if missing:
            self._repository.upsert_relations(missing)
        return self.catalog()

    def add_skill(self, skill: CanonicalSkill) -> SkillCatalog:
        catalog = self.catalog()
        if any(existing.skill_id == skill.skill_id for existing in catalog.skills):
            raise SkillCatalogInvariantError("skill_catalog:duplicate_skill_id")
        SkillCatalog(skills=(*catalog.skills, skill), relations=catalog.relations)
        self._repository.upsert_skill(skill)
        return self.catalog()

    def add_relation(
        self,
        source_skill: str,
        target_skill: str,
        relation_type: SkillRelationType,
        *,
        source: SkillRelationSource = "human",
    ) -> SkillCatalog:
        catalog = self.catalog()
        relation = self._relation(catalog, source_skill, target_skill, relation_type, source)
        SkillCatalog(skills=catalog.skills, relations=(*catalog.relations, relation))
        self._repository.upsert_relations([relation])
        return self.catalog()

    async def enrich(self, skill_names: Sequence[str]) -> SkillCatalog:
        catalog = self.catalog()
        if self._proposer is None:
            return catalog
        proposals = await self._proposer.propose(skill_names)
        relations: list[SkillRelation] = []
        for proposal in proposals.relations:
            try:
                relations.append(
                    self._relation(
                        catalog,
                        proposal.source_skill,
                        proposal.target_skill,
                        proposal.relation_type,
                        "llm_validated",
                    )
                )
            except SkillCatalogInvariantError:
                continue
        self._persist_new(catalog, relations)
        return self.catalog()

    def resolve(
        self,
        candidate: Candidate,
        requested_skills: Sequence[str],
        *,
        reference_date: date,
    ) -> tuple[SkillQualificationResult, ...]:
        return resolve_skill_qualifications(
            candidate, self.catalog(), requested_skills, reference_date=reference_date
        )

    @staticmethod
    def _relation(
        catalog: SkillCatalog,
        source_skill: str,
        target_skill: str,
        relation_type: SkillRelationType,
        source: SkillRelationSource,
    ) -> SkillRelation:
        source_canonical = catalog.resolve_canonical(source_skill)
        target_canonical = catalog.resolve_canonical(target_skill)
        if source_canonical is None or target_canonical is None:
            raise SkillCatalogInvariantError("skill_catalog:unknown_skill_name")
        return SkillRelation(
            source_skill_id=source_canonical.skill_id,
            target_skill_id=target_canonical.skill_id,
            relation_type=relation_type,
            source=source,
        )

    def _persist_new(self, catalog: SkillCatalog, relations: Sequence[SkillRelation]) -> None:
        known = {
            (relation.source_skill_id, relation.target_skill_id, relation.relation_type)
            for relation in catalog.relations
        }
        accepted: list[SkillRelation] = []
        for relation in relations:
            key = (relation.source_skill_id, relation.target_skill_id, relation.relation_type)
            if key in known:
                continue
            try:
                SkillCatalog(skills=catalog.skills, relations=(*catalog.relations, *accepted, relation))
            except SkillCatalogInvariantError:
                continue
            known.add(key)
            accepted.append(relation)
        if accepted:
            self._repository.upsert_relations(accepted)
