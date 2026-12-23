"""The shipped skill catalog, read from ``catalog.txt``."""

from __future__ import annotations

from importlib.resources import files

from job_automation.shared.errors import SkillCatalogInvariantError
from job_automation.skills.domain.models import CanonicalSkill, SkillCatalog


def _load(text: str) -> tuple[SkillCatalog, tuple[tuple[str, str], ...]]:
    """The catalog of ``catalog.txt`` with its ">" links, and the "^" links apart."""
    skills: list[CanonicalSkill] = []
    links: dict[str, list[tuple[str, str]]] = {">": [], "^": []}
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        name, aliases, relations = (part.strip() for part in [*line.split("|"), "", ""][:3])
        skills.append(CanonicalSkill(
            canonical_name=name, aliases=tuple(alias.strip() for alias in aliases.split(";") if alias.strip())
        ))  # fmt: skip
        for link in filter(None, map(str.strip, relations.split(","))):
            links[link[0]].append((name, link[1:]))
    names = {skill.canonical_name for skill in skills}
    if any(target not in names for pairs in links.values() for _, target in pairs):
        raise SkillCatalogInvariantError("skill_catalog:unknown_skill_name")
    return SkillCatalog(skills=tuple(skills), implies=tuple(links[">"])), tuple(links["^"])


_CATALOG, _OFFERS = _load(files(__package__).joinpath("catalog.txt").read_text(encoding="utf-8"))
SEED_SKILLS = _CATALOG.skills


def build_seed_catalog() -> SkillCatalog:
    return _CATALOG


def offer_catalog(catalog: SkillCatalog) -> SkillCatalog:
    """``catalog`` plus the "^" links, for choosing which jobs to offer. Claims must use ``catalog`` itself."""
    return SkillCatalog(skills=catalog.skills, implies=(*catalog.implies, *_OFFERS))
