"""Skill catalog domain: candidate skill evidence, canonical skills and acyclic relations.

This module is the pure skill domain. It imports nothing from
``job_automation.candidate`` so the catalog stays independent of résumé intake.
"""

from __future__ import annotations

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


class _SkillModel(BaseModel):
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


class CandidateSkill(_SkillModel):
    """One candidate-owned skill and the entries that support it."""

    candidate_skill_id: NonBlank
    name: NonBlank
    source_category: str | None = None
    position_ids: list[str] = Field(default_factory=list)
    project_ids: list[str] = Field(default_factory=list)
    education_ids: list[str] = Field(default_factory=list)
    credential_ids: list[str] = Field(default_factory=list)


class CanonicalSkill(_SkillModel):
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


class SkillRelation(_SkillModel):
    source_skill_id: NonBlank
    target_skill_id: NonBlank
    relation_type: SkillRelationType
    source: SkillRelationSource

    @model_validator(mode="after")
    def _no_self_loop(self) -> Self:
        if self.source_skill_id == self.target_skill_id:
            raise SkillCatalogInvariantError("skill_relation:self_loop")
        return self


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


def _has_cycle(nodes: set[str], edges: list[tuple[str, str]]) -> bool:
    adjacency: dict[str, set[str]] = {node: set() for node in nodes}
    for source, target in edges:
        adjacency[source].add(target)
    state: dict[str, int] = dict.fromkeys(nodes, 0)
    for root in sorted(nodes):
        if state[root]:
            continue
        stack: list[tuple[str, bool]] = [(root, False)]
        while stack:
            node, leaving = stack.pop()
            if leaving:
                state[node] = 2
                continue
            if state[node] == 1:
                return True
            if state[node] == 2:
                continue
            state[node] = 1
            stack.append((node, True))
            for target in adjacency[node]:
                if state[target] == 1:
                    return True
                if state[target] == 0:
                    stack.append((target, False))
    return False


class SkillCatalog(_SkillModel):
    """A validated alias map and directed relation DAG."""

    skills: tuple[CanonicalSkill, ...] = ()
    relations: tuple[SkillRelation, ...] = ()

    _components: dict[str, frozenset[str]] = PrivateAttr(default_factory=dict)

    @model_validator(mode="after")
    def _valid_catalog(self) -> Self:
        ids: set[str] = set()
        normalized_names: dict[str, str] = {}
        for skill in self.skills:
            if skill.skill_id in ids:
                raise SkillCatalogInvariantError("skill_catalog:duplicate_skill_id")
            ids.add(skill.skill_id)
            for name in (skill.canonical_name, *skill.aliases):
                key = normalize_skill_name(name)
                owner = normalized_names.setdefault(key, skill.skill_id)
                if owner != skill.skill_id:
                    raise SkillCatalogInvariantError("skill_catalog:duplicate_name")
        edges: list[tuple[str, str]] = []
        seen: set[tuple[str, str, str]] = set()
        for relation in self.relations:
            if relation.source_skill_id not in ids or relation.target_skill_id not in ids:
                raise SkillCatalogInvariantError("skill_catalog:unknown_relation_endpoint")
            edge_key = (relation.source_skill_id, relation.target_skill_id, relation.relation_type)
            if edge_key in seen:
                raise SkillCatalogInvariantError("skill_catalog:duplicate_relation")
            seen.add(edge_key)
            if relation.relation_type in ("equivalent_to", "implies"):
                edges.append((relation.source_skill_id, relation.target_skill_id))
        if _has_cycle(ids, edges):
            raise SkillCatalogInvariantError("skill_catalog:cycle_detected")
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
        if _has_cycle(set(component_of.values()), implied):
            raise SkillCatalogInvariantError("skill_catalog:cycle_detected")
        self._components = {
            skill_id: frozenset(node for node, root in component_of.items() if root == root_id)
            for skill_id, root_id in component_of.items()
        }
        return self

    def resolve_canonical(self, name: str) -> CanonicalSkill | None:
        normalized = normalize_skill_name(name)
        if not normalized:
            return None
        for skill in self.skills:
            if normalize_skill_name(skill.canonical_name) == normalized:
                return skill
            if any(normalize_skill_name(alias) == normalized for alias in skill.aliases):
                return skill
        return None

    def equivalent_component(self, skill_id: str) -> frozenset[str]:
        return self._components.get(skill_id, frozenset({skill_id}))

    def implying_descendants(self, skill_id: str) -> frozenset[str]:
        """Return skill IDs whose ``implies`` path reaches ``skill_id`` (children only)."""
        start = set(self.equivalent_component(skill_id))
        found: set[str] = set()
        frontier = set(start)
        while frontier:
            next_frontier: set[str] = set()
            for node in frontier:
                for relation in self.relations:
                    if relation.relation_type == "implies" and relation.target_skill_id == node:
                        child = self.equivalent_component(relation.source_skill_id)
                        next_frontier |= set(child) - start - found
            found |= next_frontier
            frontier = next_frontier
        return frozenset(found)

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
