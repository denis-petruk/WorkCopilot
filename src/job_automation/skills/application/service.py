"""Idempotent skill catalog seeding, validated enrichment and read-only resolution."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from job_automation.candidate.domain.models import Candidate
from job_automation.shared.errors import SkillCatalogInvariantError
from job_automation.skills.domain.models import SkillCatalog, SkillRelation
from job_automation.skills.domain.resolver import SkillQualificationResult, resolve_skill_qualifications
from job_automation.skills.domain.seed import build_seed_catalog, seed_upgrade_rows
from job_automation.skills.ports import ProposedSkillRelation, SkillRelationProposalPort, SkillRepository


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
        """Upgrade the catalog to the seed in place; validate in memory before any write."""
        catalog = self.catalog()
        skills, relations = seed_upgrade_rows(catalog, build_seed_catalog())
        if not skills and not relations:
            return catalog
        merged = {skill.skill_id: skill for skill in catalog.skills}
        merged.update((skill.skill_id, skill) for skill in skills)
        SkillCatalog(skills=tuple(merged.values()), relations=catalog.relations)
        for skill in skills:
            self._repository.upsert_skill(skill)
        # A shipped relation that would close a cycle with a stored one is left out, not fatal.
        self._persist_new(self.catalog(), relations)
        return self.catalog()

    async def enrich(self, skill_names: Sequence[str]) -> SkillCatalog:
        catalog = self.catalog()
        if self._proposer is None:
            return catalog
        proposals = await self._proposer.propose(skill_names)
        relations: list[SkillRelation] = []
        for proposal in proposals.relations:
            try:
                relations.append(_validated_relation(catalog, proposal))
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

    def _persist_new(self, catalog: SkillCatalog, relations: Sequence[SkillRelation]) -> None:
        """Store the relations the catalog does not have yet and can take without breaking it."""
        known = {relation.edge for relation in catalog.relations}
        accepted = [relation for relation in relations if relation.edge not in known]
        if not _is_valid_with(catalog, accepted):  # one by one, leaving out those that break it
            accepted = []
            for relation in relations:
                if relation.edge not in known and _is_valid_with(catalog, [*accepted, relation]):
                    known.add(relation.edge)
                    accepted.append(relation)
        if accepted:
            self._repository.upsert_relations(accepted)


def _validated_relation(catalog: SkillCatalog, proposal: ProposedSkillRelation) -> SkillRelation:
    """A model's proposal between two catalog skills; other names are refused."""
    source = catalog.resolve_canonical(proposal.source_skill)
    target = catalog.resolve_canonical(proposal.target_skill)
    if source is None or target is None:
        raise SkillCatalogInvariantError("skill_catalog:unknown_skill_name")
    return SkillRelation(
        source_skill_id=source.skill_id,
        target_skill_id=target.skill_id,
        relation_type=proposal.relation_type,
        source="llm_validated",
    )


def _is_valid_with(catalog: SkillCatalog, relations: Sequence[SkillRelation]) -> bool:
    try:
        SkillCatalog(skills=catalog.skills, relations=(*catalog.relations, *relations))
    except SkillCatalogInvariantError:
        return False
    return True
