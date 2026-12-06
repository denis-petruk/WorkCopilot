"""Deterministic in-memory upgrade of persisted ``schema_version = 1`` records."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import cast

from pydantic import ValidationError

from job_automation.candidate.dates import PartialDate, format_partial_date, parse_partial_date
from job_automation.candidate.intake_contracts import IntakeReviewState
from job_automation.candidate.models import (
    Candidate,
    IntakeGap,
    MergeAmbiguity,
    MergeConflict,
    is_http_url,
    is_prose_employment_type,
)
from job_automation.shared.errors import CandidateInvariantError
from job_automation.shared.ids import stable_id

_RETIRED_SUFFIXES = (
    ".normalized_title",
    ".specializations",
    ".role",
    ".project_type",
    ".level",
    ".years_of_experience",
)
_REMAPPED_SUFFIXES = (
    (".responsibilities", ".highlights"),
    (".achievements", ".highlights"),
    (".start", ".start_date"),
    (".end", ".end_date"),
    (".category", ".source_category"),
    (".school", ".institution"),
    (".field_of_study", ".program"),
    (".degree", ".credential"),
    (".date_achieved", ".date"),
    (".platform", ".type"),
    (".purpose", ".type"),
)
_REMAPPED_LOCATION = (
    ("location.province", "location.region"),
    ("location.apartment", "location.unit"),
    ("location.street_number", "location.street"),
    ("location.street_name", "location.street"),
    ("location.address", "location.street"),
)


def _dict(value: object) -> dict[str, object]:
    if isinstance(value, Mapping):
        return dict(cast(Mapping[str, object], value))
    return {}


def _rows(value: object) -> list[object]:
    return list(cast(list[object], value)) if isinstance(value, list) else []


def _str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _detail(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def _number_text(value: object) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return "" if value is None else str(value)


def _render_outcome(raw: object) -> str:
    item = _dict(raw)
    amount = _number_text(item.get("numeric"))
    change = _str(item.get("change_type")) or ""
    evaluation = _str(item.get("evaluation_type")) or ""
    suffix = "%" if evaluation == "%" else (f" {evaluation}" if evaluation else "")
    quantity = f"{change} {amount}{suffix}".strip()
    parts = [quantity] if quantity else []
    process = _str(item.get("process"))
    if process:
        parts.append(f"in {process}")
    skill = _str(item.get("skill"))
    if skill:
        parts.append(f"using {skill}")
    return " ".join(parts)


def _render_achievement(raw: object) -> str:
    item = _dict(raw)
    summary = _str(item.get("summary")) or ""
    outcomes = "".join(
        f" [outcome: {text}]" for outcome in _rows(item.get("outcomes")) if (text := _render_outcome(outcome))
    )
    return f"{summary}{outcomes}".strip()


def _render_achievements(values: object) -> list[str]:
    return [rendered for value in _rows(values) if (rendered := _render_achievement(value))]


def _responsibilities(item: Mapping[str, object]) -> list[str]:
    return [str(value) for value in _rows(item.get("responsibilities")) if isinstance(value, str) and value.strip()]


def _base_highlights(raw_candidate: Mapping[str, object]) -> dict[str, list[str]]:
    """Plain responsibilities stay in the conflict preview; achievements are rendered separately."""
    base: dict[str, list[str]] = {}
    for employment in _rows(raw_candidate.get("employment")):
        for position in _rows(_dict(employment).get("positions")):
            item = _dict(position)
            position_id = _str(item.get("position_id")) or stable_id("pos", _str(item.get("title")) or "")
            base[f"position:{position_id}"] = _responsibilities(item)
    for project in _rows(raw_candidate.get("projects")):
        item = _dict(project)
        project_id = _str(item.get("project_id")) or stable_id("proj", _str(item.get("name")) or "")
        base[f"project:{project_id}"] = _responsibilities(item)
    return base


def _legacy_gap(field_key: str, field: str, detail: str | None) -> IntakeGap:
    reason = f"legacy_field_retired:{field}"
    return IntakeGap(
        gap_id=stable_id("gap", field_key, reason),
        field_key=field_key,
        reason=reason,
        blocking=True,
        detail=detail,
    )


def _date(value: object) -> tuple[str | None, bool | None]:
    if isinstance(value, str):
        parsed = parse_partial_date(value)
    elif isinstance(value, Mapping):
        try:
            parsed = PartialDate.model_validate(_dict(value))
        except (ValidationError, CandidateInvariantError):
            return None, None
    else:
        return None, None
    if parsed.kind == "ongoing":
        return None, True
    return format_partial_date(parsed), (False if parsed.year is not None else None)


def _remap_field_key(key: str) -> str | None:
    if key in {"interests", "interests.items"}:
        return "interests"
    if any(key.endswith(suffix) for suffix in _RETIRED_SUFFIXES):
        return None
    for old, new in _REMAPPED_SUFFIXES:
        if key.endswith(old):
            return key[: -len(old)] + new
    for old, new in _REMAPPED_LOCATION:
        for prefix in ("personal_info.", ""):
            if key.startswith(prefix + old):
                return prefix + new + key[len(prefix + old):]
    return key


def _location(raw: object, gaps: list[IntakeGap]) -> dict[str, object] | None:
    item = _dict(raw)
    if not item:
        return None
    number = item.get("street_number")
    number_text = str(number) if isinstance(number, (int, str)) and not isinstance(number, bool) else ""
    name = _str(item.get("street_name")) or ""
    address = _str(item.get("address"))
    composed = " ".join(part for part in (number_text, name) if part).strip()
    street = composed or address
    if address and composed and address.strip() != composed:
        gaps.append(_legacy_gap("personal_info.location.street", "location.address", address))
    location: dict[str, object] = {
        "street": street or None,
        "unit": _str(item.get("apartment")),
        "city": _str(item.get("city")),
        "region": _str(item.get("province")),
        "postal_code": _str(item.get("postal_code")),
        "country": _str(item.get("country")),
    }
    return location


def _personal_info(raw: object, gaps: list[IntakeGap]) -> dict[str, object]:
    item = _dict(raw)
    return {
        "first_name": _str(item.get("first_name")),
        "middle_name": _str(item.get("middle_name")),
        "last_name": _str(item.get("last_name")),
        "preferred_name": _str(item.get("preferred_name")),
        "location": _location(item.get("location"), gaps),
        "phone_number": _str(item.get("phone_number")),
        "email": _str(item.get("email")),
        "date_of_birth": item.get("date_of_birth"),
    }


def _application_profile(raw: object) -> dict[str, object]:
    item = _dict(raw)
    authorizations: list[dict[str, object]] = []
    for entry in _rows(item.get("work_authorizations")):
        auth = _dict(entry)
        authorizations.append(
            {
                "country_code": _str(auth.get("country_code")) or "",
                "authorized": bool(auth.get("authorized")),
                "requires_sponsorship": auth.get("requires_sponsorship"),
                "authorization_type": _str(auth.get("authorization_type")),
                "valid_until": _date(auth.get("valid_until"))[0],
                "source": "human_confirmed",
                "confirmed_at": auth.get("confirmed_at"),
            }
        )
    return {
        "work_authorizations": authorizations,
        "notice_period_days": item.get("notice_period_days", 0),
        "available_from": _date(item.get("available_from"))[0],
    }


def _link(raw: object, gaps: list[IntakeGap], field_key: str) -> dict[str, object] | None:
    item = _dict(raw)
    url = _str(item.get("url")) or ""
    if not is_http_url(url):
        gaps.append(_legacy_gap(field_key, "link.url", url or None))
        return None
    platform = (_str(item.get("platform")) or "Link").strip()
    purpose = _str(item.get("purpose"))
    kind = platform if not purpose or purpose.strip().casefold() in platform.casefold() else f"{platform} ({purpose})"
    return {
        "link_id": _str(item.get("link_id")) or stable_id("lnk", url),
        "type": kind,
        "url": url.strip(),
    }


def _skill(raw: object, gaps: list[IntakeGap]) -> dict[str, object]:
    item = _dict(raw)
    skill_id = _str(item.get("candidate_skill_id")) or stable_id("csk", _str(item.get("name")) or "")
    years = item.get("years_of_experience")
    if years is not None:
        gaps.append(_legacy_gap(f"skill:{skill_id}.name", "years_of_experience", _detail(years)))
    return {
        "candidate_skill_id": skill_id,
        "name": _str(item.get("name")) or "",
        "source_category": _str(item.get("category")),
        "position_ids": [value for value in _rows(item.get("position_ids")) if isinstance(value, str)],
        "project_ids": [value for value in _rows(item.get("project_ids")) if isinstance(value, str)],
        "education_ids": [],
        "credential_ids": [],
    }


def _position(raw: object, gaps: list[IntakeGap]) -> dict[str, object]:
    item = _dict(raw)
    position_id = _str(item.get("position_id")) or stable_id("pos", _str(item.get("title")) or "")
    highlights = _responsibilities(item)
    flattened = False
    for achievement in _rows(item.get("achievements")):
        if rendered := _render_achievement(achievement):
            highlights.append(rendered)
        flattened = flattened or bool(_rows(_dict(achievement).get("outcomes")))
    if flattened:
        gaps.append(
            _legacy_gap(
                f"position:{position_id}.highlights",
                "achievements.outcomes",
                "Structured Outcome metadata flattened to highlights and conflict string_list",
            )
        )
    for field in ("normalized_title", "specializations"):
        value = item.get(field)
        if value not in (None, "", []):
            detail = (
                value
                if isinstance(value, str)
                else (", ".join(str(entry) for entry in _rows(value)) or _detail(value))
            )
            gaps.append(_legacy_gap(f"position:{position_id}.title", field, detail))
    employment_type = _str(item.get("employment_type"))
    if employment_type and is_prose_employment_type(employment_type):
        highlights.append(employment_type)
        gaps.append(
            IntakeGap(
                gap_id=stable_id("gap", f"position:{position_id}.employment_type", "misplaced_prose_recovered"),
                field_key=f"position:{position_id}.employment_type",
                reason="misplaced_prose_recovered",
                blocking=True,
                detail=employment_type,
            )
        )
        employment_type = None
    start_date, _ = _date(item.get("start"))
    end_date, is_current = _date(item.get("end"))
    return {
        "position_id": position_id,
        "title": _str(item.get("title")) or "",
        "employment_type": employment_type,
        "location": _str(item.get("location")) or "",
        "start_date": start_date,
        "end_date": end_date,
        "is_current": is_current,
        "highlights": highlights,
    }


def _employment(raw: object, gaps: list[IntakeGap]) -> dict[str, object]:
    item = _dict(raw)
    employment_id = _str(item.get("employment_id")) or stable_id("emp", _str(item.get("company")) or "")
    return {
        "employment_id": employment_id,
        "company": _str(item.get("company")) or "",
        "positions": [_position(position, gaps) for position in _rows(item.get("positions"))],
    }


def _project(raw: object, gaps: list[IntakeGap]) -> dict[str, object]:
    item = _dict(raw)
    project_id = _str(item.get("project_id")) or stable_id("proj", _str(item.get("name")) or "")
    highlights = _responsibilities(item)
    flattened = False
    for achievement in _rows(item.get("achievements")):
        if rendered := _render_achievement(achievement):
            highlights.append(rendered)
        flattened = flattened or bool(_rows(_dict(achievement).get("outcomes")))
    if flattened:
        gaps.append(
            _legacy_gap(
                f"project:{project_id}.highlights",
                "achievements.outcomes",
                "Structured Outcome metadata flattened to highlights and conflict string_list",
            )
        )
    retired = {field: item.get(field) for field in ("role", "project_type") if item.get(field) not in (None, "")}
    if retired:
        gaps.append(
            _legacy_gap(
                f"project:{project_id}.name",
                ",".join(retired),
                "; ".join(f"{key}={value}" for key, value in retired.items()),
            )
        )
    start_date, _ = _date(item.get("start"))
    end_date, is_current = _date(item.get("end"))
    links = [
        link
        for raw_link in _rows(item.get("links"))
        if (link := _link(raw_link, gaps, f"project:{project_id}.links")) is not None
    ]
    return {
        "project_id": project_id,
        "name": _str(item.get("name")) or "",
        "description": _str(item.get("description")),
        "start_date": start_date,
        "end_date": end_date,
        "is_current": is_current,
        "position_id": _str(item.get("position_id")),
        "highlights": highlights,
        "links": links,
    }


def _education(raw: object, gaps: list[IntakeGap]) -> dict[str, object]:
    item = _dict(raw)
    education_id = _str(item.get("education_id")) or stable_id("edu", _str(item.get("school")) or "")
    credential = _str(item.get("degree")) or None
    level = _str(item.get("level"))
    if level:
        promoted = not credential
        if promoted:
            credential = level
        detail = (
            f"Promoted v1 level '{level}' into credential because v1 degree was empty"
            if promoted
            else _detail(level)
        )
        gaps.append(_legacy_gap(f"education:{education_id}.credential", "level", detail))
    start_date, _ = _date(item.get("start"))
    end_date, _ = _date(item.get("end"))
    return {
        "education_id": education_id,
        "institution": _str(item.get("school")) or "",
        "program": _str(item.get("field_of_study")) or None,
        "credential": credential,
        "location": None,
        "start_date": start_date,
        "end_date": end_date,
        "end_date_status": None,
        "coursework": [],
    }


def _credential(raw: object) -> dict[str, object]:
    item = _dict(raw)
    return {
        "credential_id": _str(item.get("credential_id")) or stable_id("cred", _str(item.get("name")) or ""),
        "name": _str(item.get("name")) or "",
        "issuer": None,
        "date": _date(item.get("date_achieved"))[0],
        "description": _str(item.get("description")),
    }


def _language(raw: object) -> dict[str, object]:
    item = _dict(raw)
    return {
        "language_id": _str(item.get("language_id")) or stable_id("lang", _str(item.get("name")) or ""),
        "name": _str(item.get("name")) or "",
        "proficiency": _str(item.get("proficiency")),
    }


def _interests(raw: object) -> list[str]:
    if isinstance(raw, list):
        return [value for value in _rows(raw) if isinstance(value, str)]
    return [value for value in _rows(_dict(raw).get("items")) if isinstance(value, str)]


def _remap_keys(values: object) -> list[str]:
    keys: list[str] = []
    for value in _rows(values):
        if not isinstance(value, str):
            continue
        remapped = _remap_field_key(value)
        if remapped is not None and remapped not in keys:
            keys.append(remapped)
    return keys


def _conflict_value(value: object, value_type: str) -> object:
    if value_type == "partial_date":
        return _date(value)[0]
    if value_type == "location":
        return _location(value, [])
    return value


def _conflict(
    raw: object, gaps: list[IntakeGap], base_highlights: Mapping[str, list[str]],
) -> dict[str, object] | None:
    item = _dict(raw)
    field_key = _remap_field_key(_str(item.get("field_key")) or "")
    if field_key is None:
        gaps.append(
            _legacy_gap("resume", "conflict", _detail(item))
        )
        return None
    original_type = _str(item.get("value_type")) or "string"
    if original_type == "partial_date":
        gaps.append(
            _legacy_gap(field_key, original_type, _detail(item.get("existing_value") or item.get("incoming_value")))
        )
        value_type = "string"
    elif original_type == "achievements":
        value_type = "string_list"
    elif original_type not in ("string", "number", "boolean", "string_list", "location"):
        value_type = "string"
    else:
        value_type = original_type

    def convert(value: object) -> object:
        if original_type == "achievements":
            prefix = field_key.rsplit(".", maxsplit=1)[0]
            return [*base_highlights.get(prefix, []), *_render_achievements(value)]
        return _conflict_value(value, original_type)

    target = item.get("target_entity_id")
    if target is None and ":" in field_key.split(".", maxsplit=1)[0]:
        target = field_key.split(":", maxsplit=1)[1].split(".", maxsplit=1)[0]
    return {
        "conflict_id": _str(item.get("conflict_id")) or stable_id("conflict", field_key),
        "target_entity_id": target,
        "field_key": field_key,
        "value_type": value_type,
        "existing_value": convert(item.get("existing_value")),
        "incoming_value": convert(item.get("incoming_value")),
        "resolution_status": _str(item.get("resolution_status")) or "pending",
        "resolved_at": item.get("resolved_at"),
    }


def _ambiguity_entity(kind: str, raw: object, gaps: list[IntakeGap]) -> dict[str, object] | None:
    item = _dict(raw)
    if kind == "position":
        return _position(item, gaps)
    if kind == "project":
        return _project(item, gaps)
    if kind == "education":
        return _education(item, gaps)
    if kind == "credential":
        return _credential(item)
    if kind == "language":
        return _language(item)
    if kind == "link":
        return _link(item, gaps, _str(item.get("link_id")) or "links")
    if kind == "skill":
        return _skill(item, gaps)
    return _employment(item, gaps)


def _ambiguity(raw: object, gaps: list[IntakeGap]) -> dict[str, object] | None:
    item = _dict(raw)
    kind = _str(item.get("entity_kind")) or "employment"
    incoming_entity = _ambiguity_entity(kind, item.get("incoming_entity"), gaps)
    if incoming_entity is None:
        return None
    return {
        "ambiguity_id": _str(item.get("ambiguity_id")) or stable_id("ambiguity", kind),
        "entity_kind": kind,
        "parent_entity_id": item.get("parent_entity_id"),
        "candidate_entity_ids": [value for value in _rows(item.get("candidate_entity_ids")) if isinstance(value, str)],
        "incoming_entity": incoming_entity,
        "linked_skill_names": [value for value in _rows(item.get("linked_skill_names")) if isinstance(value, str)],
        "linked_project_ids": [value for value in _rows(item.get("linked_project_ids")) if isinstance(value, str)],
        "resolution_status": _str(item.get("resolution_status")) or "pending",
        "resolved_target_id": item.get("resolved_target_id"),
        "resolved_at": item.get("resolved_at"),
    }


def _review(
    raw: Mapping[str, object], gaps: list[IntakeGap], base_highlights: Mapping[str, list[str]],
) -> IntakeReviewState:
    item = _dict(raw)
    migrated: list[IntakeGap] = []
    for entry in _rows(item.get("gaps")):
        gap = _dict(entry)
        field_key = _remap_field_key(_str(gap.get("field_key")) or "")
        if field_key is None:
            continue
        migrated.append(
            IntakeGap(
                gap_id=_str(gap.get("gap_id")) or stable_id("gap", field_key, _str(gap.get("reason")) or ""),
                field_key=field_key,
                reason=_str(gap.get("reason")) or "legacy_gap",
                blocking=bool(gap.get("blocking")),
                detail=_str(gap.get("detail")),
            )
        )
    merged: dict[str, IntakeGap] = {gap.gap_id: gap for gap in (*migrated, *gaps)}
    ambiguities: list[MergeAmbiguity] = []
    for entry in _rows(item.get("ambiguities")):
        payload = _ambiguity(entry, gaps)
        if payload is not None:
            ambiguities.append(MergeAmbiguity.model_validate(payload))
    conflicts: list[MergeConflict] = []
    for entry in _rows(item.get("conflicts")):
        conflict = _conflict(entry, gaps, base_highlights)
        if conflict is not None:
            conflicts.append(MergeConflict.model_validate(conflict))
    base_revision = item.get("base_revision", 0)
    return IntakeReviewState(
        base_revision=base_revision if isinstance(base_revision, int) else 0,
        upfront_facts_reviewed=bool(item.get("upfront_facts_reviewed")),
        gaps=tuple(merged.values()),
        ambiguities=tuple(ambiguities),
        conflicts=tuple(conflicts),
    )


def upgrade_v1_to_v2(
    raw_candidate: Mapping[str, object],
    raw_review: Mapping[str, object] | None = None,
) -> tuple[Candidate, IntakeReviewState | None]:
    """Upgrade one persisted v1 record without touching SQLite or inventing facts."""
    data = _dict(raw_candidate)
    gaps: list[IntakeGap] = []
    payload: dict[str, object] = {
        "candidate_id": _str(data.get("candidate_id")) or "",
        "schema_version": 2,
        "revision": data.get("revision", 0),
        "intake_status": data.get("intake_status", "draft"),
        "master_artifact_id": data.get("master_artifact_id"),
        "personal_info": _personal_info(data.get("personal_info"), gaps),
        "application_profile": _application_profile(data.get("application_profile")),
        "professional_summary": _str(data.get("professional_summary")),
        "links": [
            link
            for raw_link in _rows(data.get("links"))
            if (link := _link(raw_link, gaps, "links")) is not None
        ],
        "employment": [_employment(entry, gaps) for entry in _rows(data.get("employment"))],
        "projects": [_project(entry, gaps) for entry in _rows(data.get("projects"))],
        "skills": [_skill(entry, gaps) for entry in _rows(data.get("skills"))],
        "education": [_education(entry, gaps) for entry in _rows(data.get("education"))],
        "credentials": [_credential(entry) for entry in _rows(data.get("credentials"))],
        "languages": [_language(entry) for entry in _rows(data.get("languages"))],
        "interests": _interests(data.get("interests")),
        "confirmed_fields": _remap_keys(data.get("confirmed_fields")),
        "cleared_fields": _remap_keys(data.get("cleared_fields")),
        "deleted_entity_keys": [
            value for value in _rows(data.get("deleted_entity_keys")) if isinstance(value, str)
        ],
        "confirmed_at": data.get("confirmed_at"),
    }
    try:
        candidate = Candidate.model_validate(payload)
    except ValidationError:
        raise CandidateInvariantError("migration:invalid_v1_candidate") from None
    review = _review(raw_review, gaps, _base_highlights(data)) if raw_review is not None else None
    return candidate, review
