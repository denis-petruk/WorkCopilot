"""The shipped skill catalog, read from ``catalog.txt``, and the upgrade of a stored one."""

from __future__ import annotations

import re
from importlib.resources import files

from job_automation.shared.errors import SkillCatalogInvariantError
from job_automation.skills.domain.models import (
    CanonicalSkill,
    SkillCatalog,
    SkillRelation,
    SkillRelationType,
    normalize_skill_name,
)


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
    try:
        return SkillCatalog(skills=catalog.skills, relations=(*catalog.relations, *added))
    except SkillCatalogInvariantError:  # a stored relation runs the other way
        return catalog


def seed_upgrade_rows(
    existing: SkillCatalog, seed: SkillCatalog
) -> tuple[tuple[CanonicalSkill, ...], tuple[SkillRelation, ...]]:
    """Return only the skill and relation rows that bring ``existing`` up to ``seed``."""
    owner: dict[str, str] = {}
    by_name: dict[str, CanonicalSkill] = {}
    for skill in existing.skills:
        for name in (skill.canonical_name, *skill.aliases):
            owner.setdefault(normalize_skill_name(name), skill.skill_id)
            by_name.setdefault(normalize_skill_name(name), skill)
    used_ids = {skill.skill_id for skill in existing.skills}
    id_map: dict[str, str] = {}
    changed: list[CanonicalSkill] = []
    for wanted in seed.skills:
        match = by_name.get(normalize_skill_name(wanted.canonical_name))
        if match is None and wanted.skill_id in used_ids:
            continue
        base = match or CanonicalSkill(skill_id=wanted.skill_id, canonical_name=wanted.canonical_name)
        if match is None:
            owner[normalize_skill_name(base.canonical_name)] = base.skill_id
            used_ids.add(base.skill_id)
        aliases = list(base.aliases)
        for alias in wanted.aliases:
            key = normalize_skill_name(alias)
            if key in owner:
                continue
            owner[key] = base.skill_id
            aliases.append(alias)
        id_map[wanted.skill_id] = base.skill_id
        if match is None or len(aliases) != len(base.aliases):
            changed.append(base.model_copy(update={"aliases": tuple(aliases)}))
    known = {relation.edge for relation in existing.relations}
    relations: list[SkillRelation] = []
    for relation in seed.relations:
        source, target = id_map.get(relation.source_skill_id), id_map.get(relation.target_skill_id)
        if source is None or target is None or source == target:
            continue
        moved = relation.model_copy(update={"source_skill_id": source, "target_skill_id": target})
        if moved.edge not in known:
            known.add(moved.edge)
            relations.append(moved)
    return tuple(changed), tuple(relations)
