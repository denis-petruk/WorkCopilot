"""Turn the model's reading of a résumé into the profile, keeping only what the résumé says."""

from __future__ import annotations

import re
import unicodedata
from itertools import chain
from uuid import uuid4

from pydantic import ValidationError

from job_automation.candidate.domain.dates import EducationEndStatus, in_order, iso_date
from job_automation.candidate.domain.intake import ExtractedExperience, ExtractedResume, without_invalid
from job_automation.candidate.domain.models import (
    Candidate,
    Location,
    PositionLocation,
    is_http_url,
)
from job_automation.candidate.domain.privacy import (
    match_text,
    sanitize_redacted_values,
)
from job_automation.shared.countries import NAMES, country_code, country_name
from job_automation.shared.egress import bare_link
from job_automation.shared.errors import CandidateInvariantError

_WORKPLACE = re.compile(r"\(\s*(?:hybrid|on-?site)\s*\)|\s*[|·/—–-]\s*(?:hybrid|on-?site)\b", re.IGNORECASE)
_EXPECTED = re.compile(r"expected\b[\s:,-]*", re.IGNORECASE)
_PROSE = {"description", "highlights", "coursework", "professional_summary"}
_DATES = {"start_date", "end_date", "date"}
_FREE = {"end_date_status", "type"}
_ENTRIES = ("experience", "projects", "education", "credentials", "skills", "languages")


def _words(text: str) -> list[str]:
    plain = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    return re.findall(r"[^\W_]+[+#]*", plain.casefold())


def _stem(word: str) -> str:
    return re.sub(r"(?<=\w{3})(?:ship|ing|s)$", "", word)


class _Source:
    """The résumé text that every value is looked up in."""

    def __init__(self, text: str) -> None:
        words = _words(text)
        self.words, self.joined, self.whole = {*map(_stem, words)}, "".join(words), text.casefold()

    def supports(self, field: str, value: str) -> bool:
        words = _words(value)
        if field in _FREE:
            return True
        if field == "url":
            return is_http_url(value) and bare_link(value).casefold() in self.whole
        if field in _DATES:
            return all(year in self.words for year in re.findall(r"\d{4}", value))
        if field in _PROSE:  # every number, and most of the longer words: a model may reword a little
            long = [word for word in words if len(word) > 3 and word.isalpha()]
            found = sum(_stem(word) in self.words for word in long)
            return all(word in self.words for word in words if word.isdigit()) and 5 * found >= 4 * len(long)
        joined = "".join(words)
        stated = all(_stem(word) in self.words for word in words)
        return bool(words) and (stated or (len(joined) >= 5 and joined in self.joined))

    def supported(self, value: object, field: str = "") -> object:
        """``value`` without the parts the résumé does not say."""
        if isinstance(value, dict):
            return {key: kept for key, item in value.items() if (kept := self.supported(item, key)) is not None}
        if isinstance(value, list):
            return [kept for item in value if (kept := self.supported(item, field)) is not None]
        return value if not isinstance(value, str) or self.supports(field, value) else None


def checked_extraction(payload: ExtractedResume, *, source_text: str) -> ExtractedResume:
    """The model's answer with every unsupported value gone, and the entries that lost their name with it."""
    data = _Source(source_text).supported(sanitize_redacted_values(payload.model_dump(exclude_unset=True)))
    checked = without_invalid(data)  # type: ignore[arg-type]  # a dict stays a dict
    if any(getattr(payload, name) for name in _ENTRIES) and not any(getattr(checked, name) for name in _ENTRIES):
        raise CandidateInvariantError("candidate:invalid_extracted_field")
    return checked


_YEARS = re.compile(r"\b(?:19|20)\d\d\s*(?:[–—-]|to)\s*(?:(?:19|20)\d\d|present|current|now)\b", re.IGNORECASE)


def position_location(raw: str | None) -> PositionLocation | None:
    """"remote", or the stated city, region and country. Of a whole "2024 – 2025 | Oslo, Norway" line, the place."""
    if raw and _YEARS.search(raw):
        parts = [part for part in raw.split("|") if not _YEARS.search(part)]
        raw = next((part for part in parts if "," in part or "remote" in part.casefold()), None)
    text = " ".join(_WORKPLACE.sub("", raw or "").split()).strip(" ,|-–—·/")
    if "remote" in re.split(r"\s*[,(|/)–—-]\s*", text.casefold()):
        return "remote"
    parts = [part.strip() for part in text.split(",") if part.strip()]
    code = country_code(parts[-1]) if parts and len(parts[-1]) > 2 else ""  # a bare code may be a state
    country = country_name(code) if code in NAMES else None
    parts = parts[:-1] if country else parts
    region = parts.pop() if len(parts) == 2 else None
    return Location(city=", ".join(parts) or None, region=region, country=country) if parts or country else None


def _span(start: str | None, end: str | None) -> dict[str, str | None]:
    dates = iso_date(start), iso_date(end)
    return dict(zip(("start_date", "end_date"), dates if in_order(*dates) else (None, None), strict=True))



def _has_title(role: ExtractedExperience) -> bool:
    """An activity without a role has its place and dates where the title goes: it is shown, but it is not a job."""
    return not _YEARS.search(role.title)


def _employment(payload: ExtractedResume) -> list[dict[str, object]]:
    """Positions grouped under the employer they name."""
    employers: dict[str, tuple[str, list[object]]] = {}
    for role in filter(_has_title, payload.experience):
        ongoing = (role.end_date or "").strip().casefold() in {"present", "current", "now"}
        dates = _span(role.start_date, role.end_date)
        employers.setdefault(match_text(role.company), (role.company, []))[1].append({
            "title": role.title, "employment_type": role.employment_type,
            "location": position_location(role.location), **dates,
            "is_current": ongoing if ongoing or dates["end_date"] else None, "highlights": role.highlights,
        })  # fmt: skip
    return [{"company": company, "positions": positions} for company, positions in employers.values()]


def _education(payload: ExtractedResume) -> list[dict[str, object]]:
    rows = []
    for school in payload.education:
        end = school.end_date or ""
        dates = _span(school.start_date, _EXPECTED.sub("", end))
        status: EducationEndStatus = "expected" if _EXPECTED.match(end) else school.end_date_status or "completed"
        rows.append({**school.model_dump(), **dates, "end_date_status": status if dates["end_date"] else None})
    return rows


def _skills(payload: ExtractedResume) -> list[dict[str, str | None]]:
    """Every skill once: the listed ones with their category, then those the entries show."""
    rows: dict[str, dict[str, str | None]] = {}
    for skill in payload.skills:
        rows.setdefault(match_text(skill.name), {"name": skill.name, "source_category": skill.source_category})
    shown = [entry.skills for entries in (payload.experience, payload.projects, payload.education) for entry in entries]
    for name in chain.from_iterable(shown):
        rows.setdefault(match_text(name), {"name": name})
    return list(rows.values())


def map_extracted_resume(payload: ExtractedResume) -> Candidate:
    """The profile without the person: the owner types their contacts."""
    try:
        return Candidate.model_validate({
            "candidate_id": f"cand-{uuid4().hex}",
            "professional_summary": payload.professional_summary, "employment": _employment(payload),
            "projects": [
                {**project.model_dump(), "tech_stack": ", ".join(project.skills) or None}
                for project in payload.projects
            ] + [
                {"name": role.company, "description": role.title, "highlights": role.highlights}
                for role in payload.experience if not _has_title(role)
            ],
            "skills": _skills(payload), "education": _education(payload),
            "credentials": [{**held.model_dump(), "date": iso_date(held.date)} for held in payload.credentials],
            "languages": [language.model_dump() for language in payload.languages],
            "links": [link.model_dump() for link in payload.links],
        })  # fmt: skip
    except ValidationError:
        raise CandidateInvariantError("candidate:invalid_extracted_field") from None
