"""Skill catalog domain: candidate skill evidence, canonical skills and their links.

It imports nothing from ``job_automation.candidate``, so the catalog stays independent of résumé intake.
"""

from __future__ import annotations

from collections.abc import Iterable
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


class SkillRelation(ClosedModel):
    source_skill_id: NonBlank
    target_skill_id: NonBlank
    relation_type: SkillRelationType
    source: SkillRelationSource

    @property
    def edge(self) -> tuple[str, str, str]:
        """What makes two relations the same one, whoever proposed them."""
        return self.source_skill_id, self.target_skill_id, self.relation_type


class SkillCatalog(ClosedModel):
    """An alias map and the ``implies`` links between skills; the first owner of a name keeps it."""

    skills: tuple[CanonicalSkill, ...] = ()
    relations: tuple[SkillRelation, ...] = ()

    _by_name: dict[str, CanonicalSkill] = PrivateAttr(default_factory=dict)

    @model_validator(mode="after")
    def _index(self) -> Self:
        for skill in self.skills:
            for name in (skill.canonical_name, *skill.aliases):
                self._by_name.setdefault(normalize_skill_name(name), skill)
        return self

    def resolve_canonical(self, name: str) -> CanonicalSkill | None:
        return self._by_name.get(normalize_skill_name(name))

    def names_of(self, skill_ids: Iterable[str]) -> set[str]:
        wanted = set(skill_ids)
        return {
            normalize_skill_name(name)
            for skill in self.skills
            if skill.skill_id in wanted
            for name in (skill.canonical_name, *skill.aliases)
        }

    def linked(self, skill_ids: set[str], *, upward: bool) -> set[str]:
        """The skills one ``implies`` link above (broader) or below (narrower) the given ones."""
        found: set[str] = set()
        for relation in self.relations:
            if relation.relation_type == "implies":
                near, far = relation.source_skill_id, relation.target_skill_id
                if not upward:
                    near, far = far, near
                if near in skill_ids:
                    found.add(far)
        return found

    def closure(self, skill_id: str, *, upward: bool) -> set[str]:
        """The skill and everything an ``implies`` path reaches from it."""
        seen: set[str] = set()
        frontier = {skill_id}
        while frontier:
            seen |= frontier
            frontier = self.linked(frontier, upward=upward) - seen
        return seen
