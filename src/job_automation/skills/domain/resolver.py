"""Pure deterministic qualification resolution over a Candidate and SkillCatalog.

No database, LLM or filesystem access happens here: the resolver is a function of
its inputs plus the caller-supplied reference date.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Literal

from job_automation.candidate.domain.dates import (
    ExperienceBounds,
    PartialDate,
    calculate_experience_bounds,
    parse_partial_date,
)
from job_automation.candidate.domain.models import Candidate, Position
from job_automation.skills.domain.models import CandidateSkill, SkillCatalog, normalize_skill_name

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


@dataclass(frozen=True, slots=True)
class SkillQualification:
    status: Literal["confirmed_direct", "confirmed_inherited", "missing"]
    experience: ExperienceBounds  # months with the skill; None when the profile cannot say


def _matched_intervals(
    candidate: Candidate, skills: Sequence[CandidateSkill]
) -> list[tuple[PartialDate, PartialDate]]:
    positions: dict[str, Position] = {
        position.position_id: position for employer in candidate.employment for position in employer.positions
    }
    intervals: dict[tuple[str, str], tuple[PartialDate, PartialDate]] = {}
    for position_id in sorted({ref for skill in skills for ref in skill.position_ids}):
        if (position := positions.get(position_id)) is None:
            continue
        start = parse_partial_date(position.start_date)
        end = PartialDate(kind="ongoing") if position.is_current else parse_partial_date(position.end_date)
        intervals.setdefault((start.normalized_key(), end.normalized_key()), (start, end))
    return list(intervals.values())


def resolve_skill_qualification(
    candidate: Candidate,
    catalog: SkillCatalog,
    requested_skill: str,
    *,
    reference_date: date,
) -> SkillQualification:
    """Held directly, or through a skill that implies the requested one; an unknown name needs the same words."""
    normalized = plain_skill_name(catalog, requested_skill)
    target = catalog.resolve_canonical(normalized)
    if target is None:
        matched = [skill for skill in candidate.skills if normalize_skill_name(skill.name) == normalized]
        direct = bool(matched)
    else:
        wanted = catalog.closure(target.skill_id, upward=False)
        found = [(skill, catalog.resolve_canonical(skill.name)) for skill in candidate.skills]
        matched = [skill for skill, known in found if known is not None and known.skill_id in wanted]
        direct = any(known == target for _, known in found)
    none = ExperienceBounds(0, 0, False, False)
    if not matched:
        return SkillQualification("missing", none)
    status: Literal["confirmed_direct", "confirmed_inherited"] = (
        "confirmed_direct" if direct else "confirmed_inherited"
    )
    if intervals := _matched_intervals(candidate, matched):
        return SkillQualification(status, calculate_experience_bounds(intervals, reference_date=reference_date))
    learned = any(skill.education_ids or skill.credential_ids or skill.project_ids for skill in matched)
    if direct and learned:  # learned outside a job, so no job months
        return SkillQualification(status, none)
    return SkillQualification(status, ExperienceBounds(None, None, has_unknown=True, has_coarse_year_only=False))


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
    """Normalised names a skill stands for: itself, aliases and implied skills (never ``related_to``)."""
    canonical = catalog.resolve_canonical(name)
    names = {normalize_skill_name(name)}
    if canonical is not None:
        names |= catalog.names_of(catalog.closure(canonical.skill_id, upward=True))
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
    """Per known term: itself, its aliases, implies ancestors and direct implies children. ``related_to``
    never contributes; unknown terms are omitted."""
    out: dict[str, frozenset[str]] = {}
    for term in terms:
        key = normalize_skill_name(term)
        canonical = catalog.resolve_canonical(term)
        if not key or canonical is None or key in out:
            continue
        children = catalog.linked({canonical.skill_id}, upward=False)
        kin = {key, *skill_closure(catalog, term), *catalog.names_of(children)}
        kin.discard("")
        out[key] = frozenset(kin)
    return out
