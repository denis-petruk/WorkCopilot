"""Catalog-backed implementation of the candidate ``SkillNames`` port (structural typing)."""

from __future__ import annotations

from job_automation.skills.domain.models import SkillCatalog, normalize_skill_name


class CatalogSkillNames:
    """Dedup key = the canonical name when the name or an alias resolves, else normalised text."""

    def __init__(self, catalog: SkillCatalog) -> None:
        self._catalog = catalog

    def key(self, name: str) -> str:
        resolved = self._catalog.resolve_canonical(name)
        return normalize_skill_name(name if resolved is None else resolved.canonical_name)

    def known(self, name: str) -> bool:
        return self._catalog.resolve_canonical(name) is not None
