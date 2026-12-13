"""Deterministic in-memory upgrade of persisted ``schema_version`` 1 and 2 records to v3."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Final, cast

from pydantic import ValidationError

from job_automation.candidate.domain.dates import PartialDate, format_partial_date, parse_partial_date
from job_automation.candidate.domain.extraction import match_text, normalize_position_location
from job_automation.candidate.domain.intake import IntakeReviewState
from job_automation.candidate.domain.merge import tombstone_key
from job_automation.candidate.domain.models import (
    Candidate,
    IntakeGap,
    Location,
    MergeAmbiguity,
    MergeConflict,
    is_http_url,
    is_prose_employment_type,
)
from job_automation.candidate.domain.privacy import sanitize_redacted_values
from job_automation.shared.errors import CandidateInvariantError, SchemaVersionMismatchError
from job_automation.shared.ids import stable_id

CURRENT_SCHEMA_VERSION: Final = 3
_RETIRED_PROJECT_FIELDS = frozenset({"start_date", "end_date", "is_current", "position_id"})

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


def _is_retired_project_field_key(field_key: str) -> bool:
    if not field_key.startswith("project:"):
        return False
    _, _, field = field_key.partition(".")
    return field in _RETIRED_PROJECT_FIELDS


def _normalize_v2_position_location(
    raw_loc: object, pos_id: str, gaps: list[IntakeGap], *, ambiguity_source: str | None = None,
    conflict_source: str | None = None,
) -> object:
    if raw_loc is None or raw_loc == "remote":
        return raw_loc
    if isinstance(raw_loc, Mapping):
        return dict(cast(Mapping[str, object], raw_loc))
    if isinstance(raw_loc, str):
        normalized, unparsed = normalize_position_location(raw_loc)
        if unparsed and raw_loc.strip():
            field_key = "employment" if ambiguity_source is not None else f"position:{pos_id}.location"
            safe_detail = sanitize_redacted_values(raw_loc.strip())
            gaps.append(
                IntakeGap(
                    gap_id=stable_id("gap", field_key, "location_unparsed", source)
                    if (source := ambiguity_source or conflict_source) is not None
                    else stable_id("gap", field_key, "location_unparsed"),
                    field_key=field_key,
                    reason="location_unparsed",
                    blocking=False,
                    detail=safe_detail[:200] if safe_detail else None,
                )
            )
        if isinstance(normalized, Location):
            return normalized.model_dump()
        return normalized
    return None


def _rewrite_v2_tombstone(key: str) -> str:
    if not key.startswith("project:"):
        return key
    body = key[len("project:") :]
    name = body.rsplit("::", maxsplit=1)[0]
    return tombstone_key("project", (match_text(name) if name else "",))


def _v1_review_to_v2_payload(
    raw: Mapping[str, object], gaps: list[IntakeGap], base_highlights: Mapping[str, list[str]],
) -> dict[str, object]:
    item = _dict(raw)
    migrated_gaps: list[dict[str, object]] = []
    for entry in _rows(item.get("gaps")):
        gap = _dict(entry)
        field_key = _remap_field_key(_str(gap.get("field_key")) or "")
        if field_key is None:
            continue
        migrated_gaps.append(
            {
                "gap_id": _str(gap.get("gap_id")) or stable_id("gap", field_key, _str(gap.get("reason")) or ""),
                "field_key": field_key,
                "reason": _str(gap.get("reason")) or "legacy_gap",
                "blocking": bool(gap.get("blocking")),
                "detail": _str(gap.get("detail")),
            }
        )
    ambiguities = [payload for entry in _rows(item.get("ambiguities")) if (payload := _ambiguity(entry, gaps))]
    conflicts = [
        conflict
        for entry in _rows(item.get("conflicts"))
        if (conflict := _conflict(entry, gaps, base_highlights)) is not None
    ]
    base_revision = item.get("base_revision", 0)
    return {
        "base_revision": base_revision if isinstance(base_revision, int) else 0,
        "upfront_facts_reviewed": bool(item.get("upfront_facts_reviewed")),
        "gaps": migrated_gaps,
        "ambiguities": ambiguities,
        "conflicts": conflicts,
    }


def _v1_payload_to_v2(
    raw_candidate: Mapping[str, object],
    raw_review: Mapping[str, object] | None,
) -> tuple[dict[str, object], dict[str, object] | None, list[IntakeGap]]:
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
    review_payload = (
        _v1_review_to_v2_payload(raw_review, gaps, _base_highlights(data)) if raw_review is not None else None
    )
    return payload, review_payload, gaps


def _strip_v2_project(raw: object) -> tuple[dict[str, object], dict[str, object]]:
    item = _dict(raw)
    retired = {k: item[k] for k in _RETIRED_PROJECT_FIELDS if item.get(k) is not None}
    cleaned = {k: v for k, v in item.items() if k not in _RETIRED_PROJECT_FIELDS}
    return cleaned, retired


def _v2_payload_to_v3(
    raw_candidate: Mapping[str, object],
    raw_review: Mapping[str, object] | None,
    extra_gaps: list[IntakeGap],
) -> tuple[dict[str, object], dict[str, object] | None, list[IntakeGap]]:
    payload = _dict(raw_candidate)
    payload["schema_version"] = CURRENT_SCHEMA_VERSION
    gaps = [gap for gap in extra_gaps if not _is_retired_project_field_key(gap.field_key)]

    employments: list[dict[str, object]] = []
    for raw_emp in _rows(payload.get("employment")):
        emp = _dict(raw_emp)
        positions: list[dict[str, object]] = []
        for raw_pos in _rows(emp.get("positions")):
            pos = _dict(raw_pos)
            pos_id = _str(pos.get("position_id")) or ""
            if "location" in pos:
                pos["location"] = _normalize_v2_position_location(pos.get("location"), pos_id, gaps)
            positions.append(pos)
        emp["positions"] = positions
        employments.append(emp)
    payload["employment"] = employments

    retired_projects: dict[str, dict[str, object]] = {}
    projects: list[dict[str, object]] = []
    for raw_proj in _rows(payload.get("projects")):
        cleaned, retired = _strip_v2_project(raw_proj)
        proj_id = _str(cleaned.get("project_id")) or ""
        if retired and proj_id:
            retired_projects[proj_id] = retired
        projects.append(cleaned)
    payload["projects"] = projects

    for key_field in ("confirmed_fields", "cleared_fields"):
        if key_field in payload:
            payload[key_field] = [
                key
                for key in _rows(payload.get(key_field))
                if isinstance(key, str) and not _is_retired_project_field_key(key)
            ]
    if "deleted_entity_keys" in payload:
        payload["deleted_entity_keys"] = list(
            dict.fromkeys(
                _rewrite_v2_tombstone(key)
                for key in _rows(payload.get("deleted_entity_keys"))
                if isinstance(key, str)
            )
        )

    retired_conflict_count = 0
    review_out: dict[str, object] | None = None
    if raw_review is not None:
        rev = _dict(raw_review)
        kept_gaps: list[dict[str, object]] = []
        for raw_gap in _rows(rev.get("gaps")):
            gap = _dict(raw_gap)
            fkey = _str(gap.get("field_key")) or ""
            if _is_retired_project_field_key(fkey):
                continue
            kept_gaps.append(gap)
        kept_conflicts: list[dict[str, object]] = []
        for conflict_index, raw_conflict in enumerate(_rows(rev.get("conflicts"))):
            conflict = _dict(raw_conflict)
            fkey = _str(conflict.get("field_key")) or ""
            if _is_retired_project_field_key(fkey):
                retired_conflict_count += 1
                continue
            if fkey.startswith("position:") and fkey.endswith(".location"):
                conflict["value_type"] = "position_location"
                pos_id = fkey.split(":", maxsplit=1)[1].split(".", maxsplit=1)[0]
                for val_key in ("existing_value", "incoming_value"):
                    conflict[val_key] = _normalize_v2_position_location(
                        conflict.get(val_key), pos_id, gaps,
                        conflict_source=f"conflict:{conflict_index}:{val_key}",
                    )
            kept_conflicts.append(conflict)
        kept_ambiguities: list[dict[str, object]] = []
        for amb_index, raw_amb in enumerate(_rows(rev.get("ambiguities"))):
            amb = _dict(raw_amb)
            kind = _str(amb.get("entity_kind"))
            incoming = _dict(amb.get("incoming_entity"))
            if kind == "project":
                cleaned_inc, _ = _strip_v2_project(incoming)
                amb["incoming_entity"] = cleaned_inc
            elif kind == "position" and "location" in incoming:
                pos_id = _str(incoming.get("position_id")) or ""
                incoming["location"] = _normalize_v2_position_location(
                    incoming.get("location"), pos_id, gaps, ambiguity_source=f"{amb_index}:incoming",
                )
                amb["incoming_entity"] = incoming
            elif kind == "employment":
                amb_positions: list[dict[str, object]] = []
                for pos_index, raw_pos in enumerate(_rows(incoming.get("positions"))):
                    pos = _dict(raw_pos)
                    pos_id = _str(pos.get("position_id")) or ""
                    if "location" in pos:
                        pos["location"] = _normalize_v2_position_location(
                            pos.get("location"), pos_id, gaps, ambiguity_source=f"{amb_index}:{pos_index}",
                        )
                    amb_positions.append(pos)
                incoming["positions"] = amb_positions
                amb["incoming_entity"] = incoming
            kept_ambiguities.append(amb)
        review_out = {
            "base_revision": rev.get("base_revision", 0),
            "upfront_facts_reviewed": bool(rev.get("upfront_facts_reviewed")),
            "gaps": kept_gaps,
            "ambiguities": kept_ambiguities,
            "conflicts": kept_conflicts,
        }

    if retired_projects or retired_conflict_count:
        detail_obj: dict[str, object] = dict(retired_projects)
        if retired_conflict_count:
            detail_obj["retired_conflict_count"] = retired_conflict_count
        gaps.append(
            IntakeGap(
                gap_id=stable_id("gap", "projects", "legacy_field_retired:project_dates_and_position_link"),
                field_key="projects",
                reason="legacy_field_retired:project_dates_and_position_link",
                blocking=False,
                detail=_detail(detail_obj),
            )
        )
    return payload, review_out, gaps


def _review_state_from_payload(
    raw: Mapping[str, object], extra_gaps: list[IntakeGap],
) -> IntakeReviewState:
    item = _dict(raw)
    migrated = [IntakeGap.model_validate(entry) for entry in _rows(item.get("gaps"))]
    merged: dict[str, IntakeGap] = {gap.gap_id: gap for gap in (*migrated, *extra_gaps)}
    ambiguities = [MergeAmbiguity.model_validate(entry) for entry in _rows(item.get("ambiguities"))]
    conflicts = [MergeConflict.model_validate(entry) for entry in _rows(item.get("conflicts"))]
    base_revision = item.get("base_revision", 0)
    return IntakeReviewState(
        base_revision=base_revision if isinstance(base_revision, int) else 0,
        upfront_facts_reviewed=bool(item.get("upfront_facts_reviewed")),
        gaps=tuple(merged.values()),
        ambiguities=tuple(ambiguities),
        conflicts=tuple(conflicts),
    )


def upgrade_persisted_candidate(
    version: int,
    raw_candidate: Mapping[str, object],
    raw_review: Mapping[str, object] | None = None,
) -> tuple[Candidate, IntakeReviewState | None]:
    """Upgrade a persisted v1 or v2 record to v3 in memory with one final validation."""
    if isinstance(version, bool) or version not in (1, 2, 3):
        raise SchemaVersionMismatchError("candidate:unsupported_schema_version")
    payload: dict[str, object] = _dict(raw_candidate)
    review_payload: dict[str, object] | None = _dict(raw_review) if raw_review is not None else None
    gaps: list[IntakeGap] = []
    if version == 1:
        payload, review_payload, gaps = _v1_payload_to_v2(payload, review_payload)
    if version <= 2:
        payload, review_payload, gaps = _v2_payload_to_v3(payload, review_payload, gaps)
    try:
        candidate = Candidate.model_validate(payload)
    except ValidationError:
        raise CandidateInvariantError("migration:invalid_persisted_candidate") from None
    review = _review_state_from_payload(review_payload, gaps) if review_payload is not None else None
    return candidate, review
