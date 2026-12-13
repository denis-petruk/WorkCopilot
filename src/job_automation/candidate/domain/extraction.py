"""Normalize extracted résumé evidence and map it into a v3 Candidate."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from ipaddress import ip_address
from typing import Literal, cast
from urllib.parse import urlparse
from uuid import uuid4

from pydantic import ValidationError

from job_automation.candidate.domain.dates import (
    EducationEndStatus,
    format_partial_date,
    parse_education_end_date,
    parse_iso_partial_date,
    parse_partial_date,
)
from job_automation.candidate.domain.intake import ExtractedResume
from job_automation.candidate.domain.models import (
    Candidate,
    Education,
    IntakeGap,
    Link,
    Location,
    Position,
    PositionLocation,
    Project,
    is_http_url,
    is_prose_employment_type,
    plausible_person_name,
)
from job_automation.candidate.domain.privacy import (
    LocalPIIExtraction,
    recognize_country_name,
    sanitize_redacted_values,
    trim_url_punctuation,
    url_spans,
)
from job_automation.shared.errors import CandidateInvariantError
from job_automation.shared.ids import stable_id
from job_automation.shared.llm import salvage

NoticeKind = Literal["position", "project", "education", "resume"]
_PRESENT_VALUES = {"present", "current"}
_SKILLS_HEADING = re.compile(r"[^:,;]{0,24}\bskills?\b[^:,;]{0,24}", re.IGNORECASE)
_TOP_LEVEL_COMMA = re.compile(r"[;,](?![^()]*\))")
_ENTRY_FIELDS = ("experience", "projects", "education", "credentials")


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
        for start, end in url_spans(source_text):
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
            candidate = trim_url_punctuation(url.strip())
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


def split_project_name(name: str, description: str | None) -> tuple[str, str | None]:
    """Conservatively split 'Name — Subtitle' into (name, description) when description is empty."""
    if description is not None and description.strip():
        return name, description
    for sep in (" — ", " – ", ": "):
        if sep in name:
            left, right = name.split(sep, 1)
            left, right = left.strip(), right.strip()
            if left and right and len(left) <= 80 and "," not in left:
                return left, right
    return name, description


def coursework_skill_names(coursework: Sequence[str]) -> tuple[str, ...]:
    """Extract short, skill-like tokens from coursework while ignoring long course titles."""
    found: list[str] = []
    seen: set[str] = set()
    for item in coursework:
        cleaned = item.strip()
        if (
            not cleaned
            or len(cleaned) > 32
            or any(ch in "!?;" for ch in cleaned)
            or cleaned.endswith(".")
            or ". " in cleaned
        ):
            continue
        tokens = cleaned.split()
        if not 1 <= len(tokens) <= 3 or not all(any(ch.isalpha() for ch in tok) for tok in tokens):
            continue
        key = match_text(cleaned)
        if key and key not in seen:
            seen.add(key)
            found.append(cleaned)
    return tuple(found)


def _section_items(body: str) -> list[str]:
    """Split one skills line into names: ``,`` ``;`` `` and `` split, ``A/B`` splits when each part has 3+ chars,
    parenthesised detail becomes its own skill (digits mean a duration or version, so that detail is dropped)."""
    names: list[str] = []
    for part in _TOP_LEVEL_COMMA.split(body):
        for item in re.split(r"\s+and\s+", part.strip().rstrip(".")):
            detail = re.fullmatch(r"(.+?)\s*\((.*)\)", item.strip())
            extra = [d for d in _TOP_LEVEL_COMMA.split(detail[2]) if not re.search(r"\d", d)] if detail else []
            pieces = [detail[1], *extra] if detail else [item]
            for piece in pieces:
                halves = [h.strip() for h in piece.split("/")]
                names.extend(halves if len(halves) > 1 and all(len(h) >= 3 for h in halves) else [piece.strip()])
    return [name for name in names if 0 < len(name) <= 40]


def section_skills(source_text: str) -> tuple[tuple[str, str], ...]:
    """Every skill listed in a skills section of the source, as (name, category): the line label, else the heading."""
    found: dict[str, tuple[str, str]] = {}
    heading = ""
    for raw in source_text.splitlines():
        # Strip markdown bullets, bold, and heading markers.
        line = re.sub(r"\*+|`", "", raw.strip().lstrip("-•*#").strip()).strip()
        if not line:
            continue  # a blank line does not end the section
        label, colon, rest = line.partition(":")
        if _SKILLS_HEADING.fullmatch(label.strip()):
            category, body = label.strip(), rest
            heading = "" if rest.strip() else category  # "Skills: a, b" is one line; a bare heading opens a section
        elif heading and line and (colon or re.search(r"[,;]", line) or raw.lstrip()[:1] in "-•*"):
            category, body = (label.strip(), rest) if colon else (heading, line)
        else:
            heading = ""
            continue
        for name in _section_items(body):
            found.setdefault(match_text(name), (name, category))
    return tuple(found.values())


def validate_and_normalize_extraction(payload: ExtractedResume, *, source_text: str) -> NormalizedExtraction:
    """Apply deterministic corrections the model cannot be trusted to make."""
    data: dict[str, object] = sanitize_redacted_values(payload.model_dump(exclude_unset=True))
    notices: list[ExtractionNotice] = []
    for index, entry in enumerate(_rows(data.get("experience"))):
        _recover_employment_type(entry, index, notices)
        _normalize_entry_dates(entry, "position", index, notices)
    for index, entry in enumerate(_rows(data.get("projects"))):
        raw_name = entry.get("name")
        raw_desc = entry.get("description")
        if isinstance(raw_name, str) and (raw_desc is None or isinstance(raw_desc, str)):
            entry["name"], entry["description"] = split_project_name(raw_name, raw_desc)
        _filter_links(entry, "project", index, notices, source_text)
    for index, entry in enumerate(_rows(data.get("education"))):
        _normalize_education_dates(entry, index, notices)
    _filter_links(data, "resume", 0, notices, source_text)
    listed = {match_text(str(row.get("name", ""))) for row in _rows(data.get("skills"))}  # entry skills merge later
    missing = [
        {"name": name, "source_category": category}
        for name, category in section_skills(source_text)
        if match_text(name) not in listed
    ]
    if missing:
        data["skills"] = [*_rows(data.get("skills")), *missing]
    normalized = salvage(ExtractedResume, data)  # one bad item or field is dropped, not the whole résumé
    if normalized is None or (
        any(data.get(field) for field in (*_ENTRY_FIELDS, "skills"))
        and not any(getattr(normalized, field) for field in (*_ENTRY_FIELDS, "skills"))
    ):
        raise CandidateInvariantError("candidate:invalid_extracted_field")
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


_REMOTE_EXACT = frozenset({"remote", "fully remote", "100% remote", "remote work", "work from home", "wfh"})
_REMOTE_PREFIXES = ("remote ", "remote(", "remote/", "remote-", "remote,")
_REMOTE_SUFFIXES = (" remote", "(remote)", "/remote", "-remote")


def normalize_position_location(raw: str | None) -> tuple[PositionLocation | None, bool]:
    """Parse stated position location into 'remote', structured Location, or unparsed."""
    if raw is None or not raw.strip():
        return None, False
    cleaned = " ".join(raw.strip().split())
    lowered = cleaned.casefold()
    if (
        lowered in _REMOTE_EXACT
        or lowered.startswith(_REMOTE_PREFIXES)
        or lowered.endswith(_REMOTE_SUFFIXES)
    ):
        return "remote", False
    if (country := recognize_country_name(cleaned)) is not None:
        return Location(country=country), False
    parts = [part.strip() for part in cleaned.split(",")]
    if 2 <= len(parts) <= 3 and all(parts):
        city = parts[0]
        if any(ch.isalpha() for ch in city) and not any(ch.isdigit() or ch == "/" for ch in city):
            if len(parts) == 2:
                if (part_country := recognize_country_name(parts[1])) is not None:
                    return Location(city=city, country=part_country), False
                if re.fullmatch(r"[A-Za-z]{2}", parts[1]):
                    return Location(city=city, region=parts[1].upper()), False
            else:
                part_country = recognize_country_name(parts[2])
                if part_country is not None and re.fullmatch(r"[A-Za-z]{2}", parts[1]):
                    return Location(city=city, region=parts[1].upper(), country=part_country), False
    return None, True


def map_extracted_resume_indexed(
    payload: ExtractedResume,
    local_pii: LocalPIIExtraction | None = None,
    *,
    candidate_id: str | None = None,
    id_factory: Callable[[str], str] | None = None,
) -> tuple[Candidate, tuple[str, ...], tuple[IntakeGap, ...]]:
    raw: dict[str, object] = payload.model_dump(exclude_unset=True)
    scrubbed = sanitize_redacted_values(raw)
    if scrubbed != raw:
        try:
            payload = ExtractedResume.model_validate(scrubbed)
        except ValidationError:
            raise CandidateInvariantError("candidate:invalid_extracted_field") from None
    make_id = id_factory or (lambda prefix: f"{prefix}-{uuid4().hex}")
    data: dict[str, object] = {"candidate_id": candidate_id or make_id("cand")}
    local_gaps: list[IntakeGap] = []
    personal: dict[str, object] = {}
    for name in ("first_name", "middle_name", "last_name"):
        if name in payload.model_fields_set:
            value: str | None = getattr(payload, name)
            personal[name] = (value.strip() or None) if value else None
    location: dict[str, str] = {}
    if local_pii is not None:
        for name in ("email", "phone_number"):
            if contact := getattr(local_pii, name):
                personal[name] = contact
        location = {
            name: value
            for name in ("street", "unit", "city", "region", "postal_code", "country")
            if (value := getattr(local_pii, name)) is not None
        }
    local_country = location.get("country")
    model_country = recognize_country_name(payload.location_country) if payload.location_country else None
    if (
        local_country is not None
        and model_country is not None
        and local_country.casefold() != model_country.casefold()
    ):
        local_gaps.append(
            IntakeGap(
                gap_id=stable_id("gap", "personal_info.location.country", "location_country_conflict"),
                field_key="personal_info.location.country",
                reason="location_country_conflict",
                blocking=False,
                detail=f"local={local_country}; model={model_country}",
            )
        )
    effective_country = local_country or model_country
    if effective_country is not None:
        location["country"] = effective_country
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
    for role in payload.experience or []:
        position_id = make_id("pos")
        experience_position_ids.append(position_id)
        employment_type = role.employment_type
        highlights = list(role.highlights or [])
        if employment_type is not None and is_prose_employment_type(employment_type):
            highlights.append(employment_type.strip())
            employment_type = None
        current = _is_current(role.end_date)
        normalized_loc, unparsed_loc = normalize_position_location(role.location)
        if unparsed_loc and role.location:
            field_key = f"position:{position_id}.location"
            local_gaps.append(
                IntakeGap(
                    gap_id=stable_id("gap", field_key, "location_unparsed"),
                    field_key=field_key,
                    reason="location_unparsed",
                    blocking=False,
                    detail=role.location.strip()[:200],
                )
            )
        position = Position(
            position_id=position_id,
            title=role.title,
            employment_type=employment_type,
            location=normalized_loc,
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
        add_skills(role.skills, "position_ids", position_id)
    if payload.experience is not None:
        data["employment"] = list(employments.values())

    projects: list[Project] = []
    for entry in payload.projects or []:
        project_id = make_id("proj")
        project = Project(
            project_id=project_id,
            name=entry.name,
            description=entry.description,
            highlights=list(entry.highlights or []),
            links=_map_links(
                [link.model_dump(exclude_unset=True) for link in entry.links or []],
                make_id,
            ),
        )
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
        if row.coursework:
            add_skills(list(coursework_skill_names(row.coursework)), "education_ids", education_id)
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
        return Candidate.model_validate(data), tuple(experience_position_ids), tuple(local_gaps)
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


_NAME_PREFIX = re.compile(r"^(?:curriculum vitae|résumé|resume|cv)\s*[-–—:|]\s*", re.IGNORECASE)


def name_from_source(text: str) -> tuple[str, str] | None:
    """Deterministic fallback when the model returns no name: a short capitalised line among the first lines
    ("# CV – First Last", "First Last"). Never guesses from the body."""
    seen = 0
    for raw in text.splitlines():
        line = raw.strip().lstrip("#*_ ").strip("*_ ")
        if not line:
            continue
        seen += 1
        if seen > 8:
            break
        line = _NAME_PREFIX.sub("", line).strip()
        words = line.split()
        if 2 <= len(words) <= 4 and all(w[0].isupper() and plausible_person_name(w) for w in words):
            return words[0], words[-1]
    return None


def fill_missing_name(candidate: Candidate, source_text: str) -> Candidate:
    info = candidate.personal_info
    if info.first_name or info.last_name:
        return candidate
    found = name_from_source(source_text)
    if found is None:
        return candidate
    updated = info.model_copy(update={"first_name": found[0], "last_name": found[1]})
    return candidate.model_copy(update={"personal_info": updated})
