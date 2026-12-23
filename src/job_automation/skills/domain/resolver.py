"""Pure deterministic qualification resolution over a Candidate and SkillCatalog.

No database, LLM or filesystem access happens here: the resolver is a function of
its inputs plus the caller-supplied reference date.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict

from job_automation.candidate.domain.dates import (
    ExperienceBounds,
    PartialDate,
    calculate_experience_bounds,
    parse_partial_date,
)
from job_automation.candidate.domain.models import Candidate, Position
from job_automation.shared.errors import SkillCatalogInvariantError
from job_automation.skills.domain.models import CandidateSkill, NonBlank, SkillCatalog, normalize_skill_name

SkillQualificationStatus = Literal["confirmed_direct", "confirmed_inherited", "transferable_only", "missing"]


class SkillQualificationResult(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    requested_skill: NonBlank
    canonical_skill_name: str | None = None
    status: SkillQualificationStatus
    experience: ExperienceBounds
    direct_skill_ids: tuple[str, ...] = ()
    supporting_position_ids: tuple[str, ...] = ()
    supporting_project_ids: tuple[str, ...] = ()
    supporting_education_ids: tuple[str, ...] = ()
    supporting_credential_ids: tuple[str, ...] = ()
    inherited_from: tuple[str, ...] = ()
    transferable_skills: tuple[str, ...] = ()
    unknown_years: bool = False


_FILLER = re.compile(
    r"^(?:(?:strong|solid|good|deep|proven|coding|programming|hands-on) )*(?:skills?|proficiency|experience|knowledge|"
    r"expertise) (?:in|with|of) "
)
_ASIDE = re.compile(r"\s*\([^()]*\)$")


def plain_skill_name(catalog: SkillCatalog, name: str) -> str:
    """A posting's wording of a skill, normalised: without "(MCP)" or "experience with" when only that
    stands between it and the catalog, and without a trailing aside at all for a name the catalog lacks."""
    normalized = normalize_skill_name(name)
    if catalog.resolve_canonical(normalized) is not None:
        return normalized
    return normalize_skill_name(_FILLER.sub("", _ASIDE.sub("", normalized)))


def _matched_intervals(
    candidate: Candidate, skills: Sequence[CandidateSkill]
) -> list[tuple[PartialDate, PartialDate]]:
    positions: dict[str, Position] = {
        position.position_id: position for employer in candidate.employment for position in employer.positions
    }
    intervals: dict[tuple[str, str], tuple[PartialDate, PartialDate]] = {}
    for position_id in _refs(skills, "position_ids"):
        if (position := positions.get(position_id)) is None:
            continue
        start = parse_partial_date(position.start_date)
        end = PartialDate(kind="ongoing") if position.is_current else parse_partial_date(position.end_date)
        intervals.setdefault((start.normalized_key(), end.normalized_key()), (start, end))
    return list(intervals.values())


def _refs(skills: Sequence[CandidateSkill], field: str) -> tuple[str, ...]:
    return tuple(sorted({ref for skill in skills for ref in getattr(skill, field)}))


_Named = list[tuple[CandidateSkill, str]]


def _matching_skills(
    mapped: Sequence[tuple[CandidateSkill, str | None, str]],
    catalog: SkillCatalog,
    target_id: str | None,
    normalized: str,
) -> tuple[_Named, _Named]:
    """(direct, inherited) evidence for the requested skill."""
    if target_id is None:  # not in the catalog: only the same words count
        direct = [
            (skill, name) for skill, skill_id, name in mapped
            if skill_id is None and normalize_skill_name(skill.name) == normalized
        ]
        return direct, []
    component = catalog.equivalent_component(target_id)
    direct = [(skill, name) for skill, skill_id, name in mapped if skill_id in component]
    descendants = catalog.implying_descendants(target_id)
    return direct, [(skill, name) for skill, skill_id, name in mapped if skill_id in descendants]


def _experience(
    candidate: Candidate, matched: Sequence[CandidateSkill], *, direct: bool, reference_date: date
) -> tuple[ExperienceBounds, bool]:
    """Months of experience with the matched skills, and whether some of it is undated."""
    if intervals := _matched_intervals(candidate, matched):
        bounds = calculate_experience_bounds(intervals, reference_date=reference_date)
        return bounds, bounds.has_unknown
    other_evidence = any(_refs(matched, field) for field in ("education_ids", "credential_ids", "project_ids"))
    if direct and other_evidence:  # learned outside a job, so no job months
        return ExperienceBounds(0, 0, False, False), False
    return ExperienceBounds(None, None, has_unknown=True, has_coarse_year_only=False), True


def resolve_skill_qualification(
    candidate: Candidate,
    catalog: SkillCatalog,
    requested_skill: str,
    *,
    reference_date: date,
) -> SkillQualificationResult:
    normalized = plain_skill_name(catalog, requested_skill)
    if not normalized:
        raise SkillCatalogInvariantError("skill_resolver:blank_requested_skill")
    canonical = catalog.resolve_canonical(normalized)
    canonical_name = canonical.canonical_name if canonical else None
    target_id = canonical.skill_id if canonical else None
    mapped: list[tuple[CandidateSkill, str | None, str]] = []
    for skill in candidate.skills:
        resolved = catalog.resolve_canonical(skill.name)
        mapped.append(
            (skill, resolved.skill_id if resolved else None, resolved.canonical_name if resolved else skill.name)
        )
    direct, inherited = _matching_skills(mapped, catalog, target_id, normalized)
    matched = [skill for skill, _ in (*direct, *inherited)]

    if matched:
        experience, unknown_years = _experience(
            candidate, matched, direct=bool(direct), reference_date=reference_date
        )
        return SkillQualificationResult(
            requested_skill=requested_skill,
            canonical_skill_name=canonical_name,
            status="confirmed_direct" if direct else "confirmed_inherited",
            experience=experience,
            direct_skill_ids=tuple(sorted({skill.candidate_skill_id for skill, _ in direct})),
            supporting_position_ids=_refs(matched, "position_ids"),
            supporting_project_ids=_refs(matched, "project_ids"),
            supporting_education_ids=_refs(matched, "education_ids"),
            supporting_credential_ids=_refs(matched, "credential_ids"),
            inherited_from=tuple(sorted({name for _, name in inherited})),
            unknown_years=unknown_years,
        )

    neighbors = catalog.related_neighbors(target_id) if target_id is not None else frozenset()
    transferable = tuple(
        sorted({name for _, skill_id, name in mapped if skill_id is not None and skill_id in neighbors})
    )
    return SkillQualificationResult(
        requested_skill=requested_skill,
        canonical_skill_name=canonical_name,
        status="transferable_only" if transferable else "missing",
        experience=ExperienceBounds(0, 0, False, False),
        transferable_skills=transferable,
        unknown_years=False,
    )


def resolve_skill_qualifications(
    candidate: Candidate,
    catalog: SkillCatalog,
    requested_skills: Sequence[str],
    *,
    reference_date: date,
) -> tuple[SkillQualificationResult, ...]:
    return tuple(
        resolve_skill_qualification(candidate, catalog, name, reference_date=reference_date)
        for name in requested_skills
    )


_EmploymentSpan = tuple[PartialDate, PartialDate]


def _year_only_substitutes(
    spans: Sequence[_EmploymentSpan], reference_date: date
) -> tuple[_EmploymentSpan, ...]:
    """Replace each year-only span with a month-exact span anchored at its start, sized to the midpoint of its bounds.

    Month-exact spans pass through; spans with an unknown endpoint are left untouched (HEAD behaviour).
    """
    out: list[_EmploymentSpan] = []
    for start, end in spans:
        if "unknown" in (start.kind, end.kind) or "year" not in (start.kind, end.kind):
            out.append((start, end))
            continue
        bounds = calculate_experience_bounds([(start, end)], reference_date=reference_date)
        if bounds.min_months is None or bounds.max_months is None:
            out.append((start, end))
            continue
        length = (bounds.min_months + bounds.max_months) // 2
        year = start.year or 0
        month = 1 if start.kind == "year" else (start.month or 1)
        total = year * 12 + (month - 1) + length
        out.append(
            (
                PartialDate(kind="year_month", year=year, month=month),
                PartialDate(kind="year_month", year=total // 12, month=total % 12 + 1),
            )
        )
    return tuple(out)


def total_experience_months(candidate: Candidate, *, reference_date: date) -> int | None:
    """Lower-bound months over all dated positions (overlaps merged); None when no position is dated."""
    position_ids = [
        position.position_id
        for employer in candidate.employment
        for position in employer.positions
        if position.start_date
    ]
    if not position_ids:
        return None
    every_position = CandidateSkill(
        candidate_skill_id="all-positions", name="all positions", position_ids=position_ids
    )
    intervals = _matched_intervals(candidate, [every_position])
    if not intervals:
        return None
    substituted = _year_only_substitutes(intervals, reference_date)
    return calculate_experience_bounds(substituted, reference_date=reference_date).min_months


def skill_closure(catalog: SkillCatalog, name: str) -> frozenset[str]:
    """Normalised names a skill stands for: itself, aliases, implied and equivalent skills (never ``related_to``)."""
    normalized = normalize_skill_name(name)
    canonical = catalog.resolve_canonical(name)
    if canonical is None:
        return frozenset({normalized}) if normalized else frozenset()
    names = {normalized, *catalog.names_of(catalog.implies_closure(canonical.skill_id, upward=True))}
    names.discard("")
    return frozenset(names)


def expand_terms(catalog: SkillCatalog, terms: Sequence[str], owned: Sequence[str]) -> tuple[str, ...]:
    """Terms first, then owned names whose closure contains a normalised term; stable and deduplicated."""
    wanted = {normalize_skill_name(term) for term in terms}
    out: list[str] = []
    seen: set[str] = set()
    for name in (*terms, *(n for n in owned if skill_closure(catalog, n) & wanted)):
        key = normalize_skill_name(name)
        if key and key not in seen:
            seen.add(key)
            out.append(name)
    return tuple(out)


def skill_kin(catalog: SkillCatalog, terms: Iterable[str]) -> dict[str, frozenset[str]]:
    """Per known term: itself, alias/canonical names of its equivalent component, implies ancestors and
    direct implies children. ``related_to`` never contributes; unknown terms are omitted."""
    out: dict[str, frozenset[str]] = {}
    for term in terms:
        key = normalize_skill_name(term)
        canonical = catalog.resolve_canonical(term)
        if not key or canonical is None or key in out:
            continue
        children = catalog.implies_step(catalog.equivalent_component(canonical.skill_id), upward=False)
        kin = {key, *skill_closure(catalog, term), *catalog.names_of(children)}
        kin.discard("")
        out[key] = frozenset(kin)
    return out
