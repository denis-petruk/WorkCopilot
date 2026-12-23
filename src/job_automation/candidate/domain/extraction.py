"""Turn the model's reading of a résumé into a v3 Candidate, keeping only what the résumé states."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import cast
from urllib.parse import urlparse
from uuid import uuid4

from pydantic import ValidationError

from job_automation.candidate.domain.dates import (
    EducationEndStatus,
    PartialDate,
    format_partial_date,
    parse_education_end_date,
    parse_partial_date,
)
from job_automation.candidate.domain.grounding import ground, stated_lines
from job_automation.candidate.domain.intake import ExtractedResume
from job_automation.candidate.domain.models import (
    Candidate,
    Link,
    Location,
    PositionLocation,
    is_http_url,
    is_prose_employment_type,
)
from job_automation.candidate.domain.privacy import (
    LocalPIIExtraction,
    recognize_country_name,
    sanitize_redacted_values,
    trim_url_punctuation,
    url_spans,
)
from job_automation.candidate.domain.skill_names import PlainSkillNames, SkillNames, match_text, strip_control_glyphs
from job_automation.shared.errors import CandidateInvariantError

_NON_SKILL_WORDS = frozenset({"skills", "tools", "technologies", "frameworks", "languages", "other", "misc"})
_NON_SKILL_PATTERNS = (
    re.compile(r"[A-Z][A-Za-z]+\.[A-Z]\w+"),  # Task.WhenAll
    re.compile(r"I[A-Z][a-z]+[A-Z]\w*"),  # IHttpClientFactory
    re.compile(r"[A-Z]{2,}s"),  # DTOs
)
_REQUIRED = {
    "experience": ("company", "title"), "projects": ("name",), "education": ("institution",),
    "credentials": ("name",), "skills": ("name",), "languages": ("name",),
}  # fmt: skip
_PLAIN_NAMES = PlainSkillNames()
_REMOTE = re.compile(
    r"^(?:fully |100% )?(?:remote(?:$|\s*[,(/|—–-])|work from home$|wfh$)|[ (/-]remote\)?$", re.IGNORECASE
)
_WORKPLACE = re.compile(r"\(\s*(?:hybrid|on-?site)\s*\)|\s*[|·/—–-]\s*(?:hybrid|on-?site)\b", re.IGNORECASE)


def _rows(data: Mapping[str, object], field: str) -> list[dict[str, object]]:
    value = data.get(field)
    items = cast(list[object], value) if isinstance(value, list) else []
    return [cast(dict[str, object], item) for item in items if isinstance(item, dict)]


def _text(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _parsed(raw: str | None) -> PartialDate | None:
    """``raw`` as a date; None when it is not a calendar date."""
    try:
        return parse_partial_date(raw)
    except (ValidationError, CandidateInvariantError):
        return None


def _iso(value: PartialDate | None) -> str | None:
    return None if value is None else format_partial_date(value)


def _dates(row: Mapping[str, object]) -> tuple[str | None, str | None, bool | None, EducationEndStatus | None]:
    """(start, end, ongoing, education end status); an impossible range gives no dates."""
    start = _parsed(_text(row.get("start_date")))
    end_raw = _text(row.get("end_date"))
    end = _parsed(end_raw)
    status: EducationEndStatus | None = None
    ongoing = None if end_raw is None or end is None or end.kind == "unknown" else end.kind == "ongoing"
    if end is not None and end.kind == "unknown":  # "Expected 2027"
        try:
            end_iso, status = parse_education_end_date(end_raw)
        except (ValidationError, CandidateInvariantError):
            end_iso, status = None, None
        end, ongoing = _parsed(end_iso), None
    if start is not None and end is not None and start.kind != "ongoing" and not start.precedes_or_equals(end):
        return None, None, None, None
    return _iso(start), _iso(end), ongoing, status


def normalize_position_location(raw: str | None) -> PositionLocation | None:
    """'remote', or the stated city, region and country; anything else is kept as the city, as written."""
    cleaned = " ".join((raw or "").split())
    if _REMOTE.search(cleaned):
        return "remote"
    cleaned = _WORKPLACE.sub("", cleaned).strip(" ,|-–—·/")
    if not cleaned:
        return None
    if country := recognize_country_name(cleaned):
        return Location(country=country)
    parts = [part.strip() for part in cleaned.split(",") if part.strip()]
    country = recognize_country_name(parts[-1]) if len(parts) > 1 else None
    if country:
        parts = parts[:-1]
    if len(parts) == 2 and len(parts[1]) == 2:
        return Location(city=parts[0], region=parts[1].upper(), country=country)
    if len(parts) == 2 and country:
        return Location(city=parts[0], region=parts[1], country=country)
    return Location(city=", ".join(parts), country=country)


def is_skill_name(name: str, *, names: SkillNames) -> bool:
    """A deterministic non-skill filter; catalog-known names always pass."""
    text = name.strip()
    if not text:
        return False
    if names.known(text):
        return True
    if len(text) > 80 or names.key(text) in _NON_SKILL_WORDS:
        return False
    return not any(pattern.fullmatch(text) for pattern in _NON_SKILL_PATTERNS)


def _supported_links(value: object, source_text: str) -> list[dict[str, str]]:
    """Only absolute web addresses that the résumé itself writes."""
    written = {
        (parsed.netloc.casefold(), parsed.path.rstrip("/"), parsed.query)
        for start, end in url_spans(source_text)
        for url in [source_text[start:end]]
        for parsed in [urlparse(url if "://" in url else f"https://{url}")]
    }
    kept = []
    for link in _rows({"links": value}, "links"):
        url = trim_url_punctuation(str(link.get("url", "")).strip())
        url = url if "://" in url else f"https://{url}"
        parsed = urlparse(url)
        if is_http_url(url) and (parsed.netloc.casefold(), parsed.path.rstrip("/"), parsed.query) in written:
            kept.append({"type": str(link.get("type", "")), "url": url})
    return kept


def checked_extraction(payload: ExtractedResume, *, source_text: str, names: SkillNames) -> ExtractedResume:
    """The model's answer with every unsupported value emptied, and the entries that lost their identity gone."""
    data: dict[str, object] = sanitize_redacted_values(payload.model_dump(exclude_unset=True))
    stated = "\n".join(stated_lines(source_text))  # planned and study lines support nothing
    ground(data, stated, names)
    stated_entries = 0
    for field, required in _REQUIRED.items():
        if isinstance(data.get(field), list):
            stated_entries += len(cast(list[object], data[field]))
            data[field] = [row for row in _rows(data, field) if all(_text(row.get(name)) for name in required)]
    for row in (r for r in _rows(data, "projects") if "links" in r):
        row["links"] = _supported_links(row.get("links"), source_text)
    if "links" in data:
        data["links"] = _supported_links(data["links"], source_text)
    if stated_entries and not any(data.get(field) for field in _REQUIRED):
        raise CandidateInvariantError("candidate:invalid_extracted_field")
    try:
        return ExtractedResume.model_validate(data)
    except ValidationError:
        raise CandidateInvariantError("candidate:invalid_extracted_field") from None


def _personal_info(payload: ExtractedResume, local: LocalPIIExtraction) -> dict[str, object]:
    """Contact details and address from the local scan; the model supplies only a country it can point to."""
    personal: dict[str, object] = {
        name: value for name in ("email", "phone_number") if (value := getattr(local, name))
    }
    location = {
        name: value
        for name in ("street", "unit", "city", "region", "postal_code", "country")
        if (value := getattr(local, name)) is not None
    }
    if "country" not in location and payload.location_country:
        if country := recognize_country_name(payload.location_country):
            location["country"] = country
    if location:
        personal["location"] = location
    return personal


def map_extracted_resume(
    payload: ExtractedResume,
    local: LocalPIIExtraction | None = None,
    *,
    candidate_id: str | None = None,
    id_factory: Callable[[str], str] | None = None,
    names: SkillNames = _PLAIN_NAMES,
) -> Candidate:
    make_id = id_factory or (lambda prefix: f"{prefix}-{uuid4().hex}")
    skills: dict[str, dict[str, object]] = {}

    def skill(name: str, relation: str | None = None, row_id: str = "", category: str | None = None) -> None:
        if not is_skill_name(name, names=names):
            return
        row = skills.setdefault(
            names.key(name),
            {"candidate_skill_id": make_id("csk"), "name": strip_control_glyphs(name).strip()},
        )
        if category:
            row.setdefault("source_category", category)
        if relation:
            linked = cast(list[str], row.setdefault(relation, []))
            if row_id not in linked:
                linked.append(row_id)

    for listed in payload.skills or []:
        skill(listed.name, category=listed.source_category)

    employers: dict[str, dict[str, object]] = {}
    for role in payload.experience or []:
        position_id = make_id("pos")
        start, end, ongoing, _ = _dates(role.model_dump())
        kind, highlights = role.employment_type, list(role.highlights or [])
        if kind is not None and is_prose_employment_type(kind):
            highlights.append(kind.strip())
            kind = None
        employer = employers.setdefault(
            match_text(role.company), {"employment_id": make_id("emp"), "company": role.company, "positions": []}
        )
        cast(list[object], employer["positions"]).append({
            "position_id": position_id, "title": role.title, "employment_type": kind,
            "location": normalize_position_location(role.location), "start_date": start,
            "end_date": None if ongoing else end, "is_current": ongoing, "highlights": highlights,
        })  # fmt: skip
        for name in role.skills or []:
            skill(name, "position_ids", position_id)

    projects: list[dict[str, object]] = []
    for project in payload.projects or []:
        project_id = make_id("proj")
        links = [
            Link(link_id=make_id("lnk"), type=link.type, url=link.url) for link in project.links or []
        ]
        projects.append({
            "project_id": project_id, "name": project.name, "description": project.description,
            "highlights": project.highlights or [], "tech_stack": ", ".join(project.skills or []) or None,
            "links": links,
        })  # fmt: skip
        for name in project.skills or []:
            skill(name, "project_ids", project_id)

    education: list[dict[str, object]] = []
    for school in payload.education or []:
        education_id = make_id("edu")
        start, end, _, status = _dates(school.model_dump())
        education.append({
            "education_id": education_id, "institution": school.institution, "program": school.program,
            "credential": school.credential, "location": school.location, "start_date": start, "end_date": end,
            "end_date_status": None if end is None else status or school.end_date_status or "completed",
            "coursework": school.coursework or [],
        })  # fmt: skip
        for name in school.skills or []:
            skill(name, "education_ids", education_id)

    credentials: list[dict[str, object]] = []
    for held in payload.credentials or []:
        credential_id = make_id("cred")
        credentials.append({
            "credential_id": credential_id, "name": held.name, "issuer": held.issuer,
            "date": _iso(_parsed(held.date)), "description": held.description,
        })  # fmt: skip
        for name in held.skills or []:
            skill(name, "credential_ids", credential_id)

    data: dict[str, object] = {
        "candidate_id": candidate_id or make_id("cand"),
        "personal_info": _personal_info(payload, local or LocalPIIExtraction()),
        "professional_summary": payload.professional_summary,
        "employment": list(employers.values()),
        "projects": projects,
        "skills": list(skills.values()),
        "education": education,
        "credentials": credentials,
        "languages": [
            {"language_id": make_id("lang"), "name": row.name, "proficiency": row.proficiency}
            for row in payload.languages or []
        ],
        "interests": [value.strip() for value in payload.interests or [] if value.strip()],
        "links": [
            Link(link_id=make_id("lnk"), type=link.type, url=link.url) for link in payload.links or []
        ],
    }  # fmt: skip
    try:
        return Candidate.model_validate(data)
    except (ValidationError, CandidateInvariantError):
        raise CandidateInvariantError("candidate:invalid_extracted_field") from None
