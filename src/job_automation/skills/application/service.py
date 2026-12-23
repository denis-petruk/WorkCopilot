"""Idempotent skill catalog seeding."""

from __future__ import annotations

from job_automation.skills.domain.models import SkillCatalog, normalize_skill_name
from job_automation.skills.domain.seed import build_seed_catalog
from job_automation.skills.ports import SkillRepository


class SkillCatalogService:
    """Own catalog writes; never mutate Candidate facts."""

    def __init__(self, repository: SkillRepository) -> None:
        self._repository = repository

    def catalog(self) -> SkillCatalog:
        return self._repository.load_catalog()

    def ensure_seeded(self) -> SkillCatalog:
        """Add the shipped skills, aliases and links the stored catalog lacks; nothing stored is changed."""
        stored, seed = self.catalog(), build_seed_catalog()
        taken = {skill.skill_id for skill in stored.skills}
        ids: dict[str, str] = {}
        for skill in seed.skills:
            have = stored.resolve_canonical(skill.canonical_name)
            if have is None and skill.skill_id in taken:
                continue
            base = have or skill.model_copy(update={"aliases": ()})
            known = {normalize_skill_name(alias) for alias in base.aliases}
            added = tuple(
                alias for alias in skill.aliases
                if normalize_skill_name(alias) not in known and stored.resolve_canonical(alias) is None
            )  # fmt: skip
            ids[skill.skill_id] = base.skill_id
            if have is None or added:
                self._repository.upsert_skill(base.model_copy(update={"aliases": (*base.aliases, *added)}))
        edges = {relation.edge for relation in stored.relations}
        wanted = (
            relation.model_copy(update={"source_skill_id": source, "target_skill_id": target})
            for relation in seed.relations
            if (source := ids.get(relation.source_skill_id)) and (target := ids.get(relation.target_skill_id))
            and source != target
        )  # fmt: skip
        if new := [relation for relation in wanted if relation.edge not in edges]:
            self._repository.upsert_relations(new)
        return self.catalog()
