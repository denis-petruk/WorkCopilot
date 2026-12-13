"""Catalog-backed implementation of the candidate ``SkillNames`` port (structural typing)."""

from __future__ import annotations

from job_automation.skills.domain.models import SkillCatalog, normalize_skill_name


class CatalogSkillNames:
    """Dedup key = canonical skill id when the name or an alias resolves, else normalised text.

    ``related_to`` relations never join keys: only alias resolution does.
    """

    def __init__(self, catalog: SkillCatalog) -> None:
        self._catalog = catalog

    def key(self, name: str) -> str:
        resolved = self._catalog.resolve_canonical(name)
        return resolved.skill_id if resolved is not None else normalize_skill_name(name)

    def known(self, name: str) -> bool:
        return self._catalog.resolve_canonical(name) is not None
