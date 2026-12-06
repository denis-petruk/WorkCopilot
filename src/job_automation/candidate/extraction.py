"""Map evidence into Candidate shape while retaining nested field presence."""

from __future__ import annotations

from collections.abc import Callable
from typing import cast
from uuid import uuid4

from pydantic import BaseModel, ValidationError

from job_automation.candidate.dates import PartialDate, parse_partial_date
from job_automation.candidate.intake_contracts import ExtractedAchievement, ExtractedResume, ExtractedSkill
from job_automation.candidate.models import Candidate, Position
from job_automation.candidate.privacy import LocalPIIExtraction, sanitize_redacted_values
from job_automation.shared.errors import CandidateInvariantError


def _date_fields(source: BaseModel, data: dict[str, object]) -> None:
    for name in ("start", "end", "date_achieved"):
        if name in source.model_fields_set:
            value: str | None = getattr(source, name)
            try:
                data[name] = parse_partial_date(value)
            except (ValidationError, CandidateInvariantError):
                data[name] = PartialDate()


def _achievement_fields(item: ExtractedAchievement) -> dict[str, object]:
    data: dict[str, object] = item.model_dump(exclude_unset=True)
    if item.outcomes is None:
        data.pop("outcomes", None)
    return data


def map_extracted_resume(
    payload: ExtractedResume,
    local_pii: LocalPIIExtraction | None = None,
    *,
    candidate_id: str | None = None,
    id_factory: Callable[[str], str] | None = None,
) -> Candidate:
    raw: dict[str, object] = payload.model_dump(exclude_unset=True)
    scrubbed = sanitize_redacted_values(raw)
    if scrubbed != raw:
        try:
            payload = ExtractedResume.model_validate(scrubbed)
        except ValidationError:
            raise CandidateInvariantError("candidate:invalid_extracted_field") from None
    make_id = id_factory or (lambda prefix: f"{prefix}-{uuid4().hex}")
    data: dict[str, object] = {"candidate_id": candidate_id or make_id("cand")}
    personal: dict[str, object] = {}
    for name in ("first_name", "middle_name", "last_name"):
        if name in payload.model_fields_set:
            value: str | None = getattr(payload, name)
            personal[name] = value.strip() or None if value else None
    if local_pii is not None:
        for name in ("email", "phone_number"):
            if contact := getattr(local_pii, name):
                personal[name] = contact
        location = {
            name: value
            for name in (
                "city",
                "province",
                "country",
                "postal_code",
                "address",
                "street_number",
                "street_name",
                "apartment",
            )
            if (value := getattr(local_pii, name)) is not None
        }
        if location:
            personal["location"] = location
    if personal:
        data["personal_info"] = personal
    if "professional_summary" in payload.model_fields_set:
        data["professional_summary"] = payload.professional_summary
    if payload.interests is not None:
        data["interests"] = {"items": payload.interests}

    skills: dict[str, dict[str, object]] = {}

    def add_skills(rows: list[ExtractedSkill], relation: str | None = None, row_id: str = "") -> None:
        for skill in rows:
            key = match_text(skill.name)
            skill_data: dict[str, object] = skill.model_dump(exclude_unset=True)
            target = skills.setdefault(key, {"candidate_skill_id": make_id("csk"), **skill_data})
            for key_name, value in skill_data.items():
                target.setdefault(key_name, value)
            if relation is not None:
                refs = cast(list[str], target.setdefault(relation, []))
                if row_id not in refs:
                    refs.append(row_id)

    add_skills(payload.skills or [])
    employments: dict[str, dict[str, object]] = {}
    positions_by_hint: list[tuple[str, Position]] = []
    for role in payload.experience or []:
        position_id = make_id("pos")
        fields: dict[str, object] = role.model_dump(exclude_unset=True, exclude={"skills", "company"})
        for name in ("location", "specializations", "responsibilities", "achievements"):
            if fields.get(name) is None:
                fields.pop(name, None)
        if role.achievements is not None:
            fields["achievements"] = [_achievement_fields(item) for item in role.achievements]
        _date_fields(role, fields)
        position = Position.model_validate({"position_id": position_id, **fields})
        key = match_text(role.company)
        employer = employments.setdefault(
            key,
            {"employment_id": make_id("emp"), "company": role.company, "positions": []},
        )
        positions = cast(list[Position], employer["positions"])
        positions.append(position)
        positions_by_hint.append((key, position))
        add_skills(role.skills or [], "position_ids", position_id)
    if payload.experience is not None:
        data["employment"] = list(employments.values())

    projects: list[dict[str, object]] = []
    for entry in payload.projects or []:
        project_id = make_id("proj")
        project: dict[str, object] = entry.model_dump(exclude_unset=True, exclude={"skills", "position", "links"})
        for name in ("responsibilities", "achievements"):
            if project.get(name) is None:
                project.pop(name, None)
        if entry.achievements is not None:
            project["achievements"] = [_achievement_fields(item) for item in entry.achievements]
        project["project_id"] = project_id
        _date_fields(entry, project)
        if entry.links is not None:
            project["links"] = [
                {"link_id": make_id("lnk"), **link.model_dump(exclude_unset=True)} for link in entry.links
            ]
        if hint := entry.position:
            hint_date: dict[str, object] = {}
            _date_fields(hint, hint_date)
            matched = [
                position.position_id
                for company, position in positions_by_hint
                if company == match_text(hint.company)
                and match_text(position.title) == match_text(hint.title)
                and (hint.start is None or position.start == hint_date.get("start"))
            ]
            if len(matched) == 1:
                project["position_id"] = matched[0]
        projects.append(project)
        add_skills(entry.skills or [], "project_ids", project_id)
    if payload.projects is not None:
        data["projects"] = projects
    if payload.skills is not None or skills:
        data["skills"] = list(skills.values())

    for collection, prefix, id_field in (
        ("education", "edu", "education_id"),
        ("credentials", "cred", "credential_id"),
        ("languages", "lang", "language_id"),
        ("links", "lnk", "link_id"),
    ):
        rows: list[BaseModel] | None = getattr(payload, collection)
        if rows is None:
            continue
        mapped: list[dict[str, object]] = []
        for row in rows:
            fields = row.model_dump(exclude_unset=True)
            for name in ("degree", "field_of_study", "description"):
                if fields.get(name) is None:
                    fields.pop(name, None)
            _date_fields(row, fields)
            mapped.append({id_field: make_id(prefix), **fields})
        data[collection] = mapped
    try:
        return Candidate.model_validate(data)
    except ValidationError:
        raise CandidateInvariantError("candidate:invalid_extracted_field") from None


def match_text(value: str) -> str:
    """Normalize identity keys without interpreting a title or name."""
    return " ".join(value.casefold().split()).strip(" .,:;–—-")
