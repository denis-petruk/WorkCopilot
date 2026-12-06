"""Pure deterministic qualification resolution over a Candidate and SkillCatalog.

No database, LLM or filesystem access happens here: the resolver is a function of
its inputs plus the caller-supplied reference date.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict

from job_automation.candidate.dates import (
    ExperienceBounds,
    PartialDate,
    calculate_experience_bounds,
    parse_partial_date,
)
from job_automation.candidate.models import Candidate, Position, Project
from job_automation.shared.errors import SkillCatalogInvariantError
from job_automation.skills.models import CandidateSkill, NonBlank, SkillCatalog, normalize_skill_name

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


def _matched_intervals(
    candidate: Candidate, skills: Sequence[CandidateSkill]
) -> list[tuple[PartialDate, PartialDate]]:
    positions: dict[str, Position] = {
        position.position_id: position for employer in candidate.employment for position in employer.positions
    }
    projects: dict[str, Project] = {project.project_id: project for project in candidate.projects}
    position_ids = sorted({ref for skill in skills for ref in skill.position_ids})
    project_ids = sorted({ref for skill in skills for ref in skill.project_ids})
    intervals: list[tuple[PartialDate, PartialDate]] = []
    dated_positions: set[str] = set()
    for position_id in position_ids:
        position = positions.get(position_id)
        if position is None:
            continue
        start = parse_partial_date(position.start_date)
        end = PartialDate(kind="ongoing") if position.is_current else parse_partial_date(position.end_date)
        if start.year is not None and (end.year is not None or end.kind == "ongoing"):
            dated_positions.add(position_id)
        intervals.append((start, end))
    for project_id in project_ids:
        project = projects.get(project_id)
        if project is None:
            continue
        dated = project.start_date is not None or project.end_date is not None or project.is_current is True
        if not dated:
            if project.position_id in dated_positions:
                continue
            intervals.append((PartialDate(), PartialDate()))
            continue
        start = parse_partial_date(project.start_date)
        end = PartialDate(kind="ongoing") if project.is_current else parse_partial_date(project.end_date)
        intervals.append((start, end))
    unique: list[tuple[PartialDate, PartialDate]] = []
    seen: set[tuple[str, str]] = set()
    for interval in intervals:
        key = interval[0].normalized_key(), interval[1].normalized_key()
        if key not in seen:
            seen.add(key)
            unique.append(interval)
    return unique


def resolve_skill_qualification(
    candidate: Candidate,
    catalog: SkillCatalog,
    requested_skill: str,
    *,
    reference_date: date,
) -> SkillQualificationResult:
    normalized = normalize_skill_name(requested_skill)
    if not normalized:
        raise SkillCatalogInvariantError("skill_resolver:blank_requested_skill")
    canonical = catalog.resolve_canonical(requested_skill)
    target_id = canonical.skill_id if canonical else None
    mapped: list[tuple[CandidateSkill, str | None, str]] = []
    for skill in candidate.skills:
        resolved = catalog.resolve_canonical(skill.name)
        mapped.append(
            (skill, resolved.skill_id if resolved else None, resolved.canonical_name if resolved else skill.name)
        )
    if target_id is not None:
        component = catalog.equivalent_component(target_id)
        direct = [(skill, name) for skill, skill_id, name in mapped if skill_id in component]
        descendants = catalog.implying_descendants(target_id)
        inherited = [(skill, name) for skill, skill_id, name in mapped if skill_id in descendants]
    else:
        direct = [
            (skill, name) for skill, skill_id, name in mapped
            if skill_id is None and normalize_skill_name(skill.name) == normalized
        ]
        inherited = []
    matched = [skill for skill, _ in (*direct, *inherited)]
    intervals = _matched_intervals(candidate, matched)
    position_ids = tuple(sorted({ref for skill in matched for ref in skill.position_ids}))
    project_ids = tuple(sorted({ref for skill in matched for ref in skill.project_ids}))
    education_ids = tuple(sorted({ref for skill in matched for ref in skill.education_ids}))
    credential_ids = tuple(sorted({ref for skill in matched for ref in skill.credential_ids}))
    inherited_from = tuple(sorted({name for _, name in inherited}))
    direct_ids = tuple(sorted({skill.candidate_skill_id for skill, _ in direct}))

    if direct or inherited:
        status: SkillQualificationStatus = "confirmed_direct" if direct else "confirmed_inherited"
        if intervals:
            bounds = calculate_experience_bounds(intervals, reference_date=reference_date)
            experience, unknown_years = bounds, bounds.has_unknown
        elif direct and (education_ids or credential_ids):
            experience, unknown_years = ExperienceBounds(0, 0, False, False), False
        else:
            experience = ExperienceBounds(None, None, has_unknown=True, has_coarse_year_only=False)
            unknown_years = True
        return SkillQualificationResult(
            requested_skill=requested_skill,
            canonical_skill_name=canonical.canonical_name if canonical else None,
            status=status,
            experience=experience,
            direct_skill_ids=direct_ids,
            supporting_position_ids=position_ids,
            supporting_project_ids=project_ids,
            supporting_education_ids=education_ids,
            supporting_credential_ids=credential_ids,
            inherited_from=inherited_from,
            unknown_years=unknown_years,
        )

    neighbors = catalog.related_neighbors(target_id) if target_id is not None else frozenset()
    transferable = tuple(
        sorted({name for _, skill_id, name in mapped if skill_id is not None and skill_id in neighbors})
    )
    return SkillQualificationResult(
        requested_skill=requested_skill,
        canonical_skill_name=canonical.canonical_name if canonical else None,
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
