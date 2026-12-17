"""Conservative recovery of literal résumé role and date evidence for manual review."""

from __future__ import annotations

import re

from pydantic import ValidationError

from job_automation.candidate.domain.dates import format_partial_date, parse_partial_date
from job_automation.candidate.domain.intake import ExtractedExperience
from job_automation.candidate.domain.privacy import HEADING_KEYS, resume_heading, sanitize_redacted_values
from job_automation.candidate.domain.skill_names import match_text, strip_control_glyphs
from job_automation.shared.errors import CandidateInvariantError

_ROLE_DATE = (
    r"(?:(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|"
    r"aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?\s+)?"
    r"(?:19|20)\d{2}(?:-\d{2}){0,2}"
)
ROLE_DATES = re.compile(
    rf"\b({_ROLE_DATE})\s*(?:to|[-–—])\s*({_ROLE_DATE}|Present|Current)(?=\s*(?:\)?\s*$|[|·;]))",
    re.IGNORECASE,
)
ROLE_BULLETS = ("- ", "• ", "* ", "– ")
_TITLE_CUE = re.compile(
    r"\b(?:administrator|analyst|architect|assistant|consultant|coordinator|designer|developer|director|"
    r"engineer|founder|intern|lead|maintainer|manager|member|mentor|officer|researcher|specialist|student|"
    r"technician|volunteer)\b",
    re.IGNORECASE,
)
_ROLE_SEPARATORS = re.compile(r"\s+(?:—|–|at)\s+", re.IGNORECASE)
_UNVERIFIED = re.compile(
    r"^(?:planned|future|upcoming|unverified|not yet verified|current study|career goals?|roadmap)\b",
    re.IGNORECASE,
)


def role_metadata_dates(line: str) -> re.Match[str] | None:
    if len(line) > 120 or line.startswith(ROLE_BULLETS) or resume_heading(line):
        return None
    if match := ROLE_DATES.search(line):
        prefix = line[:match.start()].strip()
        if prefix in {"", "("} or (
            len(prefix) <= 75
            and prefix.endswith(("|", "·", ";"))
            and not any(sep in prefix[:-1] for sep in (" — ", " – ", " | ", " at "))
        ):
            return match
    return None


def _identity(raw: str) -> tuple[str, str] | None:
    parts = [part.strip() for part in _ROLE_SEPARATORS.split(raw.strip().rstrip("(|·; "))]
    if len(parts) != 2 or any(not part or len(part) > 100 for part in parts):
        return None
    title_a, title_b = (bool(_TITLE_CUE.search(part)) for part in parts)
    if title_a == title_b:  # Never guess which side is the employer.
        return None
    title, company = (parts[0], parts[1]) if title_a else (parts[1], parts[0])
    title, company = sanitize_redacted_values(title), sanitize_redacted_values(company)
    return (title, company) if title and company else None


def anchored_role_evidence(source: str) -> tuple[ExtractedExperience, ...]:
    """Return only evidence in explicit experience/leadership sections; absence is not proof of no role."""
    lines = strip_control_glyphs(source).splitlines()
    roles: dict[tuple[str, str, str, str], ExtractedExperience] = {}
    in_roles = False
    for index, raw in enumerate(lines):
        line = raw.strip()
        if heading := resume_heading(line):
            in_roles = HEADING_KEYS.get(heading["label"].lower()) in {"experience", "leadership"}
            continue
        if _UNVERIFIED.match(line) and not line.startswith(ROLE_BULLETS):
            in_roles = False
        if not in_roles or not line or line.startswith(ROLE_BULLETS):
            continue
        date = ROLE_DATES.search(line)
        metadata_index = index
        header = line[:date.start()] if date else line
        if date is None and index + 1 < len(lines):
            date = role_metadata_dates(lines[index + 1].strip())
            metadata_index += 1
        if date is None or (identity := _identity(header)) is None:
            continue
        try:
            start, end = parse_partial_date(date[1]), parse_partial_date(date[2])
        except (ValidationError, CandidateInvariantError):
            continue
        if not start.precedes_or_equals(end) or not (start_text := format_partial_date(start)):
            continue
        end_text = "Present" if end.kind == "ongoing" else format_partial_date(end)
        if end_text is None:
            continue
        title, company = identity
        key = (match_text(title), match_text(company), start_text, end_text)
        highlights = list(roles[key].highlights or []) if key in roles else []
        for raw_bullet in lines[metadata_index + 1:]:
            bullet = raw_bullet.strip()
            if not bullet.startswith(ROLE_BULLETS):
                break
            if (fact := sanitize_redacted_values(bullet[2:])) and fact not in highlights:
                highlights.append(fact)
        roles[key] = ExtractedExperience(
            company=company, title=title, start_date=start_text, end_date=end_text,
            highlights=highlights or None,
        )
    return tuple(roles.values())
