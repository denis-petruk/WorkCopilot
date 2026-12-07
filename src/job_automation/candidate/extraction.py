"""Normalize extracted résumé evidence and map it into a v2 Candidate."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from ipaddress import ip_address
from typing import Literal, cast
from urllib.parse import urlparse
from uuid import uuid4

from pydantic import ValidationError

from job_automation.candidate.dates import (
    EducationEndStatus,
    format_partial_date,
    parse_education_end_date,
    parse_iso_partial_date,
    parse_partial_date,
)
from job_automation.candidate.intake_contracts import ExtractedResume
from job_automation.candidate.models import (
    Candidate,
    Education,
    IntakeGap,
    Link,
    Position,
    Project,
    is_http_url,
    is_prose_employment_type,
)
from job_automation.candidate.privacy import (
    LocalPIIExtraction,
    _trim_url_punctuation,
    _url_spans,
    sanitize_redacted_values,
)
from job_automation.shared.errors import CandidateInvariantError
from job_automation.shared.ids import stable_id

NoticeKind = Literal["position", "project", "education", "resume"]
_PRESENT_VALUES = {"present", "current"}


@dataclass(frozen=True, slots=True)
class ExtractionNotice:
    """One deterministic correction or drop made after model extraction."""

    entity_kind: NoticeKind
    item_index: int
    field_name: str
    reason: str
    blocking: bool
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class NormalizedExtraction:
    payload: ExtractedResume
    notices: tuple[ExtractionNotice, ...]


def _text(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _strings(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item.strip() for item in cast(list[object], value) if isinstance(item, str) and item.strip()]


def _rows(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    return [cast(dict[str, object], item) for item in cast(list[object], value) if isinstance(item, dict)]


def _valid_url_authority(netloc: str, hostname: str | None, port: int | None) -> bool:
    if not hostname or hostname.endswith("..") or netloc.endswith(":"):
        return False
    try:
        ip_address(hostname)
    except ValueError:
        labels = hostname.rstrip(".").split(".")
        if not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label, re.IGNORECASE)
                   for label in labels):
            return False
    return port is None or 0 <= port <= 65535


def _supported_url(url: object, source_text: str) -> bool:
    if not isinstance(url, str):
        return False
    try:
        if not is_http_url(url):
            return False
        parsed = urlparse(url.strip())
        if not _valid_url_authority(parsed.netloc, parsed.hostname, parsed.port):
            return False
        probe = (
            parsed.scheme.casefold(), parsed.netloc.casefold(), parsed.path, parsed.params, parsed.query,
            parsed.fragment,
        )
        for start, end in _url_spans(source_text):
            token = source_text[start:end]
            try:
                source = urlparse(token if token.lower().startswith(("http://", "https://")) else "https://" + token)
                if not _valid_url_authority(source.netloc, source.hostname, source.port):
                    continue
            except ValueError:
                continue
            source_parts = (
                source.scheme.casefold(), source.netloc.casefold(), source.path, source.params, source.query,
                source.fragment,
            )
            if probe == source_parts:
                return True
    except ValueError:
        return False
    return False


def _recover_employment_type(
    entry: dict[str, object], index: int, notices: list[ExtractionNotice]
) -> None:
    raw = entry.get("employment_type")
    if not isinstance(raw, str) or not is_prose_employment_type(raw):
        return
    entry["employment_type"] = None
    entry["highlights"] = [*_strings(entry.get("highlights")), raw.strip()]
    notices.append(
        ExtractionNotice("position", index, "employment_type", "misplaced_prose_recovered", True, raw.strip())
    )


def _resolve_education_end_status(
    end_iso: str | None, detected: EducationEndStatus | None, stated: object
) -> EducationEndStatus | None:
    if end_iso is None:
        return None
    if detected == "expected" or stated == "expected":
        return "expected"
    if stated == "completed":
        return "completed"
    return detected


def _normalize_entry_dates(
    entry: dict[str, object], kind: NoticeKind, index: int, notices: list[ExtractionNotice]
) -> None:
    start_raw = _text(entry.get("start_date"))
    end_raw = _text(entry.get("end_date"))
    try:
        start = parse_partial_date(start_raw)
        end = parse_partial_date(end_raw)
    except (ValidationError, CandidateInvariantError):
        entry["start_date"] = None
        entry["end_date"] = None
        notices.append(
            ExtractionNotice(
                kind, index, "end_date", "date_consistency_requires_review", True, f"{start_raw} .. {end_raw}"
            )
        )
        return
    if start.kind == "ongoing":
        start = parse_partial_date(None)
    if start.year is not None and end.year is not None and not start.precedes_or_equals(end):
        entry["start_date"] = None
        entry["end_date"] = None
        notices.append(
            ExtractionNotice(
                kind, index, "end_date", "date_consistency_requires_review", True, f"{start_raw} .. {end_raw}"
            )
        )
        return
    entry["start_date"] = format_partial_date(start)
    entry["end_date"] = "Present" if end.kind == "ongoing" else format_partial_date(end)


def _normalize_education_dates(entry: dict[str, object], index: int, notices: list[ExtractionNotice]) -> None:
    start_raw = _text(entry.get("start_date"))
    end_raw = _text(entry.get("end_date"))
    try:
        start_iso = format_partial_date(parse_partial_date(start_raw))
        end_iso, detected = parse_education_end_date(end_raw)
    except (ValidationError, CandidateInvariantError):
        entry["start_date"] = None
        entry["end_date"] = None
        entry["end_date_status"] = None
        notices.append(
            ExtractionNotice(
                "education",
                index,
                "end_date",
                "date_consistency_requires_review",
                True,
                f"{start_raw} .. {end_raw}",
            )
        )
        return
    if start_iso is not None and end_iso is not None:
        if not parse_iso_partial_date(start_iso).precedes_or_equals(parse_iso_partial_date(end_iso)):
            entry["start_date"] = None
            entry["end_date"] = None
            entry["end_date_status"] = None
            notices.append(
                ExtractionNotice(
                    "education",
                    index,
                    "end_date",
                    "date_consistency_requires_review",
                    True,
                    f"{start_raw} .. {end_raw}",
                )
            )
            return
    entry["start_date"] = start_iso
    entry["end_date"] = end_iso
    entry["end_date_status"] = _resolve_education_end_status(end_iso, detected, entry.get("end_date_status"))


def _filter_links(
    container: dict[str, object], kind: NoticeKind, index: int, notices: list[ExtractionNotice], source_text: str
) -> None:
    links = container.get("links")
    if not isinstance(links, list):
        return
    kept: list[object] = []
    for link in cast(list[object], links):
        url = link.get("url") if isinstance(link, dict) else None
        if isinstance(url, str):
            candidate = _trim_url_punctuation(url.strip())
            if not candidate.lower().startswith(("http://", "https://")):
                candidate = "https://" + candidate
            if _supported_url(candidate, source_text):
                url = candidate
                assert isinstance(link, dict)
                link["url"] = url
        if _supported_url(url, source_text):
            kept.append(link)
            continue
        notices.append(
            ExtractionNotice(kind, index, "links", "unsupported_url_dropped", False, _text(url))
        )
    container["links"] = kept


def validate_and_normalize_extraction(payload: ExtractedResume, *, source_text: str) -> NormalizedExtraction:
    """Apply deterministic corrections the model cannot be trusted to make."""
    data: dict[str, object] = sanitize_redacted_values(payload.model_dump(exclude_unset=True))
    notices: list[ExtractionNotice] = []
    for index, entry in enumerate(_rows(data.get("experience"))):
        _recover_employment_type(entry, index, notices)
        _normalize_entry_dates(entry, "position", index, notices)
    for index, entry in enumerate(_rows(data.get("projects"))):
        _normalize_entry_dates(entry, "project", index, notices)
        _filter_links(entry, "project", index, notices, source_text)
    for index, entry in enumerate(_rows(data.get("education"))):
        _normalize_education_dates(entry, index, notices)
    _filter_links(data, "resume", 0, notices, source_text)
    try:
        normalized = ExtractedResume.model_validate(data)
    except ValidationError:
        raise CandidateInvariantError("candidate:invalid_extracted_field") from None
    return NormalizedExtraction(normalized, tuple(notices))


def _iso_date(raw: str | None) -> str | None:
    try:
        return format_partial_date(parse_partial_date(raw))
    except (ValidationError, CandidateInvariantError):
        return None


def _education_end(raw: str | None) -> tuple[str | None, EducationEndStatus | None]:
    try:
        return parse_education_end_date(raw)
    except (ValidationError, CandidateInvariantError):
        return None, None


def _is_current(raw: str | None) -> bool | None:
    if raw is None:
        return None
    if raw.strip().casefold() in _PRESENT_VALUES:
        return True
    try:
        return False if parse_partial_date(raw).year is not None else None
    except (ValidationError, CandidateInvariantError):
        return None


def _map_links(links: Sequence[object] | None, make_id: Callable[[str], str]) -> list[Link]:
    mapped: list[Link] = []
    for link in links or []:
        if isinstance(link, dict) and is_http_url(str(link.get("url", ""))):
            mapped.append(
                Link(link_id=make_id("lnk"), type=str(link.get("type", "")), url=str(link.get("url", "")).strip())
            )
    return mapped


def map_extracted_resume_indexed(
    payload: ExtractedResume,
    local_pii: LocalPIIExtraction | None = None,
    *,
    candidate_id: str | None = None,
    id_factory: Callable[[str], str] | None = None,
) -> tuple[Candidate, tuple[str, ...]]:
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
            personal[name] = (value.strip() or None) if value else None
    if local_pii is not None:
        for name in ("email", "phone_number"):
            if contact := getattr(local_pii, name):
                personal[name] = contact
        location = {
            name: value
            for name in ("street", "unit", "city", "region", "postal_code", "country")
            if (value := getattr(local_pii, name)) is not None
        }
        if location:
            personal["location"] = location
    if personal:
        data["personal_info"] = personal
    if "professional_summary" in payload.model_fields_set:
        data["professional_summary"] = payload.professional_summary
    if payload.interests is not None:
        data["interests"] = [value.strip() for value in payload.interests if value.strip()]

    skills: dict[str, dict[str, object]] = {}

    def add_skills(names: list[str] | None, relation: str | None = None, row_id: str = "") -> None:
        for name in names or []:
            key = match_text(name)
            if not key:
                continue
            target = skills.setdefault(key, {"candidate_skill_id": make_id("csk"), "name": name.strip()})
            if relation is not None and row_id:
                refs = cast(list[str], target.setdefault(relation, []))
                if row_id not in refs:
                    refs.append(row_id)

    for skill in payload.skills or []:
        key = match_text(skill.name)
        target = skills.setdefault(key, {"candidate_skill_id": make_id("csk"), "name": skill.name.strip()})
        if skill.source_category is not None:
            target.setdefault("source_category", skill.source_category)

    employments: dict[str, dict[str, object]] = {}
    experience_position_ids: list[str] = []
    positions_by_hint: list[tuple[str, Position]] = []
    for role in payload.experience or []:
        position_id = make_id("pos")
        experience_position_ids.append(position_id)
        employment_type = role.employment_type
        highlights = list(role.highlights or [])
        if employment_type is not None and is_prose_employment_type(employment_type):
            highlights.append(employment_type.strip())
            employment_type = None
        current = _is_current(role.end_date)
        position = Position(
            position_id=position_id,
            title=role.title,
            employment_type=employment_type,
            location=role.location or "",
            start_date=_iso_date(role.start_date),
            end_date=None if current else _iso_date(role.end_date),
            is_current=current,
            highlights=highlights,
        )
        key = match_text(role.company)
        employer = employments.setdefault(
            key,
            {"employment_id": make_id("emp"), "company": role.company, "positions": []},
        )
        positions = cast(list[Position], employer["positions"])
        positions.append(position)
        positions_by_hint.append((key, position))
        add_skills(role.skills, "position_ids", position_id)
    if payload.experience is not None:
        data["employment"] = list(employments.values())

    projects: list[Project] = []
    for entry in payload.projects or []:
        project_id = make_id("proj")
        current = _is_current(entry.end_date)
        project = Project(
            project_id=project_id,
            name=entry.name,
            description=entry.description,
            start_date=_iso_date(entry.start_date),
            end_date=None if current else _iso_date(entry.end_date),
            is_current=current,
            highlights=list(entry.highlights or []),
            links=_map_links(
                [link.model_dump(exclude_unset=True) for link in entry.links or []],
                make_id,
            ),
        )
        if hint := entry.position:
            hint_start = _iso_date(hint.start_date)
            matched = [
                position.position_id
                for company, position in positions_by_hint
                if company == match_text(hint.company)
                and match_text(position.title) == match_text(hint.title)
                and (hint.start_date is None or position.start_date == hint_start)
            ]
            if len(matched) == 1:
                project = project.model_copy(update={"position_id": matched[0]})
        projects.append(project)
        add_skills(entry.skills, "project_ids", project_id)
    if payload.projects is not None:
        data["projects"] = projects

    education: list[Education] = []
    for row in payload.education or []:
        education_id = make_id("edu")
        end_iso, detected = _education_end(row.end_date)
        status = _resolve_education_end_status(end_iso, detected, row.end_date_status)
        education.append(
            Education(
                education_id=education_id,
                institution=row.institution,
                program=row.program,
                credential=row.credential,
                location=row.location,
                start_date=_iso_date(row.start_date),
                end_date=end_iso,
                end_date_status=status,
                coursework=list(row.coursework or []),
            )
        )
        add_skills(row.skills, "education_ids", education_id)
    if payload.education is not None:
        data["education"] = education

    credentials: list[dict[str, object]] = []
    for credential_entry in payload.credentials or []:
        credential_id = make_id("cred")
        credentials.append(
            {
                "credential_id": credential_id,
                "name": credential_entry.name,
                "issuer": credential_entry.issuer,
                "date": _iso_date(credential_entry.date),
                "description": credential_entry.description,
            }
        )
        add_skills(credential_entry.skills, "credential_ids", credential_id)
    if payload.credentials is not None:
        data["credentials"] = credentials

    if payload.languages is not None:
        data["languages"] = [
            {"language_id": make_id("lang"), "name": row.name, "proficiency": row.proficiency}
            for row in payload.languages
        ]
    if payload.links is not None:
        data["links"] = _map_links([link.model_dump(exclude_unset=True) for link in payload.links], make_id)
    if payload.skills is not None or skills:
        data["skills"] = list(skills.values())
    try:
        return Candidate.model_validate(data), tuple(experience_position_ids)
    except (ValidationError, CandidateInvariantError):
        raise CandidateInvariantError("candidate:invalid_extracted_field") from None


def map_extracted_resume(
    payload: ExtractedResume,
    local_pii: LocalPIIExtraction | None = None,
    *,
    candidate_id: str | None = None,
    id_factory: Callable[[str], str] | None = None,
) -> Candidate:
    return map_extracted_resume_indexed(
        payload,
        local_pii,
        candidate_id=candidate_id,
        id_factory=id_factory,
    )[0]


def bind_extraction_notices(
    candidate: Candidate,
    notices: tuple[ExtractionNotice, ...] | list[ExtractionNotice],
    *,
    position_ids: Sequence[str] | None = None,
) -> tuple[IntakeGap, ...]:
    """Attach each notice to the stable entity ID allocated during mapping."""
    ordered_positions = (
        list(position_ids)
        if position_ids is not None
        else [position.position_id for employer in candidate.employment for position in employer.positions]
    )
    ids_by_kind: dict[str, list[str]] = {
        "position": ordered_positions,
        "project": [project.project_id for project in candidate.projects],
        "education": [entry.education_id for entry in candidate.education],
    }
    gaps: dict[str, IntakeGap] = {}
    for notice in notices:
        if notice.entity_kind == "resume":
            field_key = notice.field_name
        else:
            ids = ids_by_kind[notice.entity_kind]
            if not 0 <= notice.item_index < len(ids):
                continue
            field_key = f"{notice.entity_kind}:{ids[notice.item_index]}.{notice.field_name}"
        gap = IntakeGap(
            gap_id=stable_id("gap", field_key, notice.reason),
            field_key=field_key,
            reason=notice.reason,
            blocking=notice.blocking,
            detail=notice.detail,
        )
        gaps.setdefault(gap.gap_id, gap)
    return tuple(gaps.values())


def match_text(value: str) -> str:
    """Normalize identity keys without interpreting a title or name."""
    return " ".join(value.casefold().split()).strip(" .,:;–—-")
