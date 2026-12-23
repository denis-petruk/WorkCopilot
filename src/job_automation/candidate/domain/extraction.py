"""Turn the model's reading of a résumé into a v3 Candidate, keeping only what the résumé states."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from functools import partial
from typing import TypeVar, cast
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
from job_automation.candidate.domain.grounding import ground, rows_of, stated_lines
from job_automation.candidate.domain.intake import (
    ExtractedCredential,
    ExtractedEducation,
    ExtractedExperience,
    ExtractedLink,
    ExtractedProject,
    ExtractedResume,
    without_invalid,
)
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
_PLAIN_NAMES = PlainSkillNames()
_Entry = TypeVar("_Entry", ExtractedExperience, ExtractedProject, ExtractedEducation, ExtractedCredential)
_ENTRIES = ("experience", "projects", "education", "credentials", "skills", "languages")
_REMOTE = re.compile(
    r"^(?:fully |100% )?(?:remote(?:$|\s*[,(/|—–-])|work from home$|wfh$)|[ (/-]remote\)?$", re.IGNORECASE
)
_WORKPLACE = re.compile(r"\(\s*(?:hybrid|on-?site)\s*\)|\s*[|·/—–-]\s*(?:hybrid|on-?site)\b", re.IGNORECASE)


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
    for link in rows_of({"links": value}, "links"):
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
    stated_entries = sum(len(rows_of(data, field)) for field in _ENTRIES)
    ground(data, stated, names)
    for row in (r for r in (*rows_of(data, "projects"), data) if "links" in r):
        row["links"] = _supported_links(row["links"], source_text)
    checked = without_invalid(data)  # an entry that lost its name, employer or school goes with it
    if stated_entries and not any(getattr(checked, field) for field in _ENTRIES):
        raise CandidateInvariantError("candidate:invalid_extracted_field")
    return checked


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


class _SkillBook:
    """One row per skill, linked to every entry that shows it."""

    def __init__(self, names: SkillNames, make_id: Callable[[str], str]) -> None:
        self.names, self.make_id = names, make_id
        self.rows: dict[str, dict[str, object]] = {}

    def add(self, name: str, category: str | None = None) -> dict[str, object] | None:
        if not is_skill_name(name, names=self.names):
            return None
        row = self.rows.setdefault(
            self.names.key(name),
            {"candidate_skill_id": self.make_id("csk"), "name": strip_control_glyphs(name).strip()},
        )
        if category:
            row.setdefault("source_category", category)
        return row

    def link(self, listed: list[str] | None, relation: str, entry_id: str) -> None:
        for name in listed or []:
            if (row := self.add(name)) is not None:
                linked = cast(list[str], row.setdefault(relation, []))
                if entry_id not in linked:
                    linked.append(entry_id)


def _linked_rows(
    kind: str, prefix: str, entries: list[_Entry] | None, row: Callable[[_Entry], dict[str, object]], *,
    make_id: Callable[[str], str], skills: _SkillBook,
) -> list[dict[str, object]]:
    """One profile row per entry, with an id that the entry's skills point back to."""
    rows: list[dict[str, object]] = []
    for entry in entries or []:
        entry_id = make_id(prefix)
        rows.append({f"{kind}_id": entry_id, **row(entry)})
        skills.link(entry.skills, f"{kind}_ids", entry_id)
    return rows


def _position(role: ExtractedExperience) -> dict[str, object]:
    start, end, ongoing, _ = _dates(role.model_dump())
    kind, highlights = role.employment_type, list(role.highlights or [])
    if kind is not None and is_prose_employment_type(kind):
        highlights.append(kind.strip())
        kind = None
    return {
        "title": role.title, "employment_type": kind, "location": normalize_position_location(role.location),
        "start_date": start, "end_date": None if ongoing else end, "is_current": ongoing, "highlights": highlights,
    }  # fmt: skip


def _links(links: list[ExtractedLink] | None, make_id: Callable[[str], str]) -> list[Link]:
    return [Link(link_id=make_id("lnk"), type=link.type, url=link.url) for link in links or []]


def _project(project: ExtractedProject, make_id: Callable[[str], str]) -> dict[str, object]:
    return {
        "name": project.name, "description": project.description, "highlights": project.highlights or [],
        "tech_stack": ", ".join(project.skills or []) or None, "links": _links(project.links, make_id),
    }  # fmt: skip


def _school(school: ExtractedEducation) -> dict[str, object]:
    start, end, _, status = _dates(school.model_dump())
    return {
        "institution": school.institution, "program": school.program, "credential": school.credential,
        "location": school.location, "start_date": start, "end_date": end,
        "end_date_status": None if end is None else status or school.end_date_status or "completed",
        "coursework": school.coursework or [],
    }  # fmt: skip


def _credential(held: ExtractedCredential) -> dict[str, object]:
    return {**held.model_dump(include={"name", "issuer", "description"}), "date": _iso(_parsed(held.date))}


def map_extracted_resume(
    payload: ExtractedResume,
    local: LocalPIIExtraction | None = None,
    *,
    candidate_id: str | None = None,
    id_factory: Callable[[str], str] | None = None,
    names: SkillNames = _PLAIN_NAMES,
) -> Candidate:
    make_id = id_factory or (lambda prefix: f"{prefix}-{uuid4().hex}")
    skills = _SkillBook(names, make_id)
    for listed in payload.skills or []:
        skills.add(listed.name, listed.source_category)
    link = partial(_linked_rows, make_id=make_id, skills=skills)
    positions = link("position", "pos", payload.experience, _position)
    projects = link("project", "proj", payload.projects, partial(_project, make_id=make_id))
    education = link("education", "edu", payload.education, _school)
    credentials = link("credential", "cred", payload.credentials, _credential)
    employers: dict[str, dict[str, object]] = {}  # positions grouped under the employer they name
    for role, position in zip(payload.experience or [], positions, strict=True):
        employer = employers.setdefault(
            match_text(role.company), {"employment_id": make_id("emp"), "company": role.company, "positions": []}
        )
        cast(list[object], employer["positions"]).append(position)
    data: dict[str, object] = {
        "candidate_id": candidate_id or make_id("cand"),
        "personal_info": _personal_info(payload, local or LocalPIIExtraction()),
        "professional_summary": payload.professional_summary,
        "employment": list(employers.values()),
        "projects": projects,
        "skills": list(skills.rows.values()),
        "education": education,
        "credentials": credentials,
        "languages": [
            {"language_id": make_id("lang"), "name": row.name, "proficiency": row.proficiency}
            for row in payload.languages or []
        ],
        "interests": [value.strip() for value in payload.interests or [] if value.strip()],
        "links": _links(payload.links, make_id),
    }  # fmt: skip
    try:
        return Candidate.model_validate(data)
    except (ValidationError, CandidateInvariantError):
        raise CandidateInvariantError("candidate:invalid_extracted_field") from None
