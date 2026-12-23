"""The shipped skill catalog, read from ``catalog.txt``."""

from __future__ import annotations

import re
from importlib.resources import files

from job_automation.shared.errors import SkillCatalogInvariantError
from job_automation.skills.domain.models import CanonicalSkill, SkillCatalog, SkillRelation, SkillRelationType


def _slug(name: str) -> str:
    return "sk-" + re.sub(r"[^a-z0-9]+", "-", name.casefold().replace("+", "p").replace("#", "sharp")).strip("-")


def _load(text: str) -> tuple[tuple[CanonicalSkill, ...], tuple[SkillRelation, ...], tuple[tuple[str, str], ...]]:
    """Parse ``catalog.txt``; ``SkillCatalog`` validates the result."""
    skills: list[CanonicalSkill] = []
    links: list[tuple[str, str]] = []
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        name, aliases, relations = (part.strip() for part in [*line.split("|"), "", ""][:3])
        skill_id = None
        if name.startswith("["):
            skill_id, name = (part.strip() for part in name[1:].split("]", 1))
        skills.append(
            CanonicalSkill(
                skill_id=skill_id or _slug(name),
                canonical_name=name,
                aliases=tuple(alias.strip() for alias in aliases.split(";") if alias.strip()),
            )
        )
        links.extend((skills[-1].skill_id, link.strip()) for link in relations.split(",") if link.strip())
    ids = {skill.canonical_name: skill.skill_id for skill in skills}
    rows: dict[tuple[str, str, str], SkillRelation] = {}
    offers: list[tuple[str, str]] = []
    pairs: set[frozenset[str]] = set()
    for source, link in links:
        if link.startswith("^"):  # by name: a stored catalog may use other ids
            names = {skill.skill_id: skill.canonical_name for skill in skills}
            offers.append((names[source], link[1:]))
            continue
        kind: SkillRelationType = "implies" if link.startswith(">") else "related_to"
        target = ids.get(link[1:])
        if target is None:
            raise SkillCatalogInvariantError("skill_catalog:unknown_skill_name")
        if kind == "related_to":  # one row per pair: the relation reads both ways
            if frozenset((source, target)) in pairs:
                continue
            pairs.add(frozenset((source, target)))
        rows[source, target, kind] = SkillRelation(
            source_skill_id=source, target_skill_id=target, relation_type=kind, source="seed"
        )
    return tuple(skills), tuple(rows.values()), tuple(offers)


SEED_SKILLS, SEED_RELATIONS, _OFFERS = _load(files(__package__).joinpath("catalog.txt").read_text(encoding="utf-8"))


def build_seed_catalog() -> SkillCatalog:
    return SkillCatalog(skills=SEED_SKILLS, relations=SEED_RELATIONS)


def offer_catalog(catalog: SkillCatalog) -> SkillCatalog:
    """``catalog`` plus the "^" links, for choosing which jobs to offer. Claims must use ``catalog`` itself."""
    known = {relation.edge for relation in catalog.relations}
    added: list[SkillRelation] = []
    for held, asked in _OFFERS:
        source, target = catalog.resolve_canonical(held), catalog.resolve_canonical(asked)
        if source is not None and target is not None and source.skill_id != target.skill_id:
            link = SkillRelation(
                source_skill_id=source.skill_id, target_skill_id=target.skill_id, relation_type="implies",
                source="seed",
            )  # fmt: skip
            if link.edge not in known:
                added.append(link)
    return SkillCatalog(skills=catalog.skills, relations=(*catalog.relations, *added))
