"""Skill catalog domain: candidate skill evidence, canonical skills and their links.

It imports nothing from ``job_automation.candidate``, so the catalog stays independent of résumé intake.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Annotated, Self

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
    canonical_name: NonBlank
    aliases: tuple[NonBlank, ...] = ()


class SkillCatalog(ClosedModel):
    """An alias map and the links between skills; the first owner of a name keeps it."""

    skills: tuple[CanonicalSkill, ...] = ()
    implies: tuple[tuple[str, str], ...] = ()  # (held skill, broader skill it proves), by canonical name

    _by_name: dict[str, CanonicalSkill] = PrivateAttr(default_factory=dict)

    @model_validator(mode="after")
    def _index(self) -> Self:
        for skill in self.skills:
            for name in (skill.canonical_name, *skill.aliases):
                self._by_name.setdefault(normalize_skill_name(name), skill)
        return self

    def resolve_canonical(self, name: str) -> CanonicalSkill | None:
        return self._by_name.get(normalize_skill_name(name))

    def names_of(self, canonical: Iterable[str]) -> set[str]:
        wanted = set(canonical)
        return {
            normalize_skill_name(name)
            for skill in self.skills
            if skill.canonical_name in wanted
            for name in (skill.canonical_name, *skill.aliases)
        }

    def closure(self, name: str, *, upward: bool) -> set[str]:
        """The skill and every broader (``upward``) or narrower one that a path of links reaches from it."""
        links = self.implies if upward else [(broad, narrow) for narrow, broad in self.implies]
        seen: set[str] = set()
        frontier = {name}
        while frontier:
            seen |= frontier
            frontier = {far for near, far in links if near in frontier} - seen
        return seen
