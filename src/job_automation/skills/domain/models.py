"""Skill catalog domain: candidate skill evidence, canonical skills and acyclic relations.

This module is the pure skill domain. It imports nothing from
``job_automation.candidate`` so the catalog stays independent of résumé intake.
"""

from __future__ import annotations

from collections.abc import Iterable, Set
from graphlib import CycleError, TopologicalSorter
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ModelWrapValidatorHandler,
    PrivateAttr,
    StringConstraints,
    ValidationError,
    model_validator,
)

from job_automation.shared.errors import SkillCatalogInvariantError

NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
SkillRelationType = Literal["equivalent_to", "implies", "related_to"]
SkillRelationSource = Literal["seed", "human", "llm_validated"]
_NORMALIZE_STRIP = " .,:;–—-"


def normalize_skill_name(value: str) -> str:
    """Case-fold and collapse whitespace so aliases compare predictably."""
    return " ".join(value.casefold().split()).strip(_NORMALIZE_STRIP)


class ClosedModel(BaseModel):
    """Unknown fields are refused without naming them, and input is never echoed in an error."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    @model_validator(mode="wrap")
    @classmethod
    def _hide_unknown_fields(cls, data: object, handler: ModelWrapValidatorHandler[Self]) -> Self:
        try:
            return handler(data)
        except ValidationError as exc:
            if any(error["type"] == "extra_forbidden" for error in exc.errors(include_input=False)):
                raise ValueError("candidate:invalid_fields") from None
            raise


class CandidateSkill(ClosedModel):
    """One candidate-owned skill and the entries that support it."""

    candidate_skill_id: NonBlank
    name: NonBlank
    source_category: str | None = None
    position_ids: list[str] = Field(default_factory=list)
    project_ids: list[str] = Field(default_factory=list)
    education_ids: list[str] = Field(default_factory=list)
    credential_ids: list[str] = Field(default_factory=list)


class CanonicalSkill(ClosedModel):
    skill_id: NonBlank
    canonical_name: NonBlank
    aliases: tuple[NonBlank, ...] = ()

    @model_validator(mode="after")
    def _unique_normalized_aliases(self) -> Self:
        normalized = [normalize_skill_name(alias) for alias in self.aliases]
        if any(not alias for alias in normalized) or len(set(normalized)) != len(normalized):
            raise SkillCatalogInvariantError("canonical_skill:duplicate_alias")
        if normalize_skill_name(self.canonical_name) in normalized:
            raise SkillCatalogInvariantError("canonical_skill:alias_equals_name")
        return self


class SkillRelation(ClosedModel):
    source_skill_id: NonBlank
    target_skill_id: NonBlank
    relation_type: SkillRelationType
    source: SkillRelationSource

    @model_validator(mode="after")
    def _no_self_loop(self) -> Self:
        if self.source_skill_id == self.target_skill_id:
            raise SkillCatalogInvariantError("skill_relation:self_loop")
        return self

    @property
    def edge(self) -> tuple[str, str, str]:
        """What makes two relations the same one, whoever proposed them."""
        return self.source_skill_id, self.target_skill_id, self.relation_type


def _undirected_components(nodes: set[str], edges: list[tuple[str, str]]) -> dict[str, str]:
    parent = {node: node for node in nodes}

    def find(node: str) -> str:
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    for source, target in edges:
        first, second = find(source), find(target)
        if first != second:
            parent[second] = first
    return {node: find(node) for node in nodes}


def _require_acyclic(edges: list[tuple[str, str]]) -> None:
    graph: TopologicalSorter[str] = TopologicalSorter()
    for source, target in edges:
        graph.add(target, source)
    try:
        graph.prepare()
    except CycleError:
        raise SkillCatalogInvariantError("skill_catalog:cycle_detected") from None


class SkillCatalog(ClosedModel):
    """A validated alias map and directed relation DAG."""

    skills: tuple[CanonicalSkill, ...] = ()
    relations: tuple[SkillRelation, ...] = ()

    _components: dict[str, frozenset[str]] = PrivateAttr(default_factory=dict)
    _by_name: dict[str, CanonicalSkill] = PrivateAttr(default_factory=dict)

    @model_validator(mode="after")
    def _valid_catalog(self) -> Self:
        ids = self._index_names()
        self._check_relations(ids)
        equivalent = [
            (relation.source_skill_id, relation.target_skill_id)
            for relation in self.relations
            if relation.relation_type == "equivalent_to"
        ]
        component_of = _undirected_components(ids, equivalent)
        implied: list[tuple[str, str]] = []
        for relation in self.relations:
            if relation.relation_type == "implies":
                source, target = component_of[relation.source_skill_id], component_of[relation.target_skill_id]
                if source == target:
                    raise SkillCatalogInvariantError("skill_catalog:cycle_detected")
                implied.append((source, target))
        _require_acyclic(implied)
        self._components = {
            skill_id: frozenset(node for node, root in component_of.items() if root == root_id)
            for skill_id, root_id in component_of.items()
        }
        return self

    def _index_names(self) -> set[str]:
        """Every skill id; each name or alias may belong to one skill only."""
        ids: set[str] = set()
        owners: dict[str, str] = {}
        for skill in self.skills:
            if skill.skill_id in ids:
                raise SkillCatalogInvariantError("skill_catalog:duplicate_skill_id")
            ids.add(skill.skill_id)
            for name in (skill.canonical_name, *skill.aliases):
                key = normalize_skill_name(name)
                if owners.setdefault(key, skill.skill_id) != skill.skill_id:
                    raise SkillCatalogInvariantError("skill_catalog:duplicate_name")
                self._by_name[key] = skill
        return ids

    def _check_relations(self, ids: set[str]) -> None:
        edges: list[tuple[str, str]] = []
        seen: set[tuple[str, str, str]] = set()
        for relation in self.relations:
            if relation.source_skill_id not in ids or relation.target_skill_id not in ids:
                raise SkillCatalogInvariantError("skill_catalog:unknown_relation_endpoint")
            if relation.edge in seen:
                raise SkillCatalogInvariantError("skill_catalog:duplicate_relation")
            seen.add(relation.edge)
            if relation.relation_type in ("equivalent_to", "implies"):
                edges.append((relation.source_skill_id, relation.target_skill_id))
        _require_acyclic(edges)

    def resolve_canonical(self, name: str) -> CanonicalSkill | None:
        return self._by_name.get(normalize_skill_name(name))

    def equivalent_component(self, skill_id: str) -> frozenset[str]:
        return self._components.get(skill_id, frozenset({skill_id}))

    def names_of(self, skill_ids: Iterable[str]) -> set[str]:
        """Normalised canonical names and aliases of the given skills."""
        wanted = set(skill_ids)
        return {
            normalize_skill_name(name)
            for skill in self.skills
            if skill.skill_id in wanted
            for name in (skill.canonical_name, *skill.aliases)
        }

    def implies_step(self, skill_ids: Set[str], *, upward: bool) -> set[str]:
        """The skills one ``implies`` link above (broader) or below (narrower) the given ones."""
        found: set[str] = set()
        for relation in self.relations:
            if relation.relation_type == "implies":
                near, far = relation.source_skill_id, relation.target_skill_id
                if not upward:
                    near, far = far, near
                if near in skill_ids:
                    found |= self.equivalent_component(far)
        return found

    def implies_closure(self, skill_id: str, *, upward: bool) -> frozenset[str]:
        """The skill's equivalents and everything an ``implies`` path reaches from them."""
        seen: set[str] = set()
        frontier = set(self.equivalent_component(skill_id))
        while frontier:
            seen |= frontier
            frontier = self.implies_step(frontier, upward=upward) - seen
        return frozenset(seen)

    def implying_descendants(self, skill_id: str) -> frozenset[str]:
        """Return skill IDs whose ``implies`` path reaches ``skill_id`` (children only)."""
        return self.implies_closure(skill_id, upward=False) - self.equivalent_component(skill_id)

    def related_neighbors(self, skill_id: str) -> frozenset[str]:
        component = self.equivalent_component(skill_id)
        neighbors: set[str] = set()
        for relation in self.relations:
            if relation.relation_type != "related_to":
                continue
            if relation.target_skill_id in component:
                neighbors |= self.equivalent_component(relation.source_skill_id)
            if relation.source_skill_id in component:
                neighbors |= self.equivalent_component(relation.target_skill_id)
        return frozenset(neighbors - component)
