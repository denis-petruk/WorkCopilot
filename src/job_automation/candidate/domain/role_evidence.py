"""Conservative recovery of literal résumé role and date evidence for manual review."""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from pydantic import ValidationError

from job_automation.candidate.domain.dates import format_partial_date, parse_partial_date
from job_automation.candidate.domain.intake import ExtractedExperience, ExtractedProject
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
_ROLE_SECTIONS = frozenset({"experience", "leadership"})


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


def _single_identity(raw: str) -> tuple[str, str] | None:
    """A one-part leadership heading with no organization on its line, e.g. 'Community Lead & Mentor'."""
    text = raw.strip().rstrip("(|·; ")
    if not text or len(text) > 100 or _ROLE_SEPARATORS.search(text) or text.endswith((".", ",")):
        return None
    title = sanitize_redacted_values(text)
    return (title, "") if title else None


@dataclass(frozen=True)
class _Anchor:
    title: str
    company: str
    start: str
    end: str
    dates: str  # the date range as stated in the source
    location: str | None
    bullets: tuple[str, ...]

    @property
    def key(self) -> tuple[str, str, str, str]:
        return (match_text(self.title), match_text(self.company), self.start, self.end)


def _headers(lines: list[str], sections: frozenset[str]) -> Iterator[tuple[int, str, str | None]]:
    """(index, line, section) for every line inside the given sections that may head an entry."""
    in_roles = False
    section: str | None = None
    for index, raw in enumerate(lines):
        line = raw.strip()
        if heading := resume_heading(line):
            section = HEADING_KEYS.get(heading["label"].lower())
            in_roles = section in sections
            continue
        if _UNVERIFIED.match(line) and not line.startswith(ROLE_BULLETS):
            in_roles = False
        if in_roles and line and not line.startswith(ROLE_BULLETS):
            yield index, line, section


def date_texts(date: re.Match[str]) -> tuple[str, str] | None:
    """The stated range as stored dates; None when it is not a usable range."""
    try:
        start, end = parse_partial_date(date[1]), parse_partial_date(date[2])
    except (ValidationError, CandidateInvariantError):
        return None
    if not start.precedes_or_equals(end) or not (start_text := format_partial_date(start)):
        return None
    end_text = "Present" if end.kind == "ongoing" else format_partial_date(end)
    return None if end_text is None else (start_text, end_text)


def bullet_facts(lines: Sequence[str]) -> tuple[str, ...]:
    """The bullets that open ``lines``, scrubbed."""
    bullets: list[str] = []
    for raw in lines:
        bullet = raw.strip()
        if not bullet.startswith(ROLE_BULLETS):
            break
        if fact := sanitize_redacted_values(bullet[2:].strip()):
            bullets.append(fact)
    return tuple(bullets)


def _anchor(lines: list[str], index: int, line: str, section: str | None) -> _Anchor | None:
    """The entry headed by this line, whose dates are on it or on the next one."""
    date = ROLE_DATES.search(line)
    header = line[:date.start()] if date else line
    metadata_index = index
    if date is None and index + 1 < len(lines):
        date = role_metadata_dates(lines[index + 1].strip())
        metadata_index += 1
    if date is None:
        return None
    identity = _identity(header)
    if identity is None and section == "leadership" and metadata_index != index:
        identity = _single_identity(header)  # heading line, then a 'place | dates' metadata line
    if identity is None or (span := date_texts(date)) is None:
        return None
    location = None
    if metadata_index != index:
        prefix = lines[metadata_index].strip()[:date.start()].strip().rstrip("(|·;").strip()
        location = sanitize_redacted_values(prefix) or None
    return _Anchor(*identity, *span, date[0], location, bullet_facts(lines[metadata_index + 1:]))


def _anchors(source: str, sections: frozenset[str]) -> Iterator[_Anchor]:
    """Yield each dated 'title — organization' entry under the given section keys, with its bullets."""
    lines = strip_control_glyphs(source).splitlines()
    for index, line, section in _headers(lines, sections):
        if anchor := _anchor(lines, index, line, section):
            yield anchor


def _merged_bullets(previous: list[str] | None, anchor: _Anchor) -> list[str]:
    highlights = list(previous or [])
    for fact in anchor.bullets:
        if fact not in highlights:
            highlights.append(fact)
    return highlights


def anchored_role_evidence(
    source: str, *, sections: frozenset[str] = _ROLE_SECTIONS,
) -> tuple[ExtractedExperience, ...]:
    """Return only evidence in explicit experience/leadership sections; absence is not proof of no role."""
    roles: dict[tuple[str, str, str, str], ExtractedExperience] = {}
    for anchor in _anchors(source, sections):
        if not anchor.company:  # a one-part leadership heading is never a role
            continue
        highlights = _merged_bullets(roles[anchor.key].highlights if anchor.key in roles else None, anchor)
        roles[anchor.key] = ExtractedExperience(
            company=anchor.company, title=anchor.title, start_date=anchor.start, end_date=anchor.end,
            highlights=highlights or None,
        )
    return tuple(roles.values())


def anchored_leadership_projects(source: str) -> tuple[tuple[str, ExtractedProject], ...]:
    """Dated leadership/community entries as (organization, project); organization, place and dates stay as stated."""
    found: dict[tuple[str, str, str, str], tuple[str, ExtractedProject]] = {}
    for anchor in _anchors(source, frozenset({"leadership"})):
        previous = found[anchor.key][1].highlights if anchor.key in found else None
        highlights = _merged_bullets(previous, anchor)
        description = " · ".join(part for part in (anchor.company, anchor.location, anchor.dates) if part)
        found[anchor.key] = (anchor.company, ExtractedProject(
            name=anchor.title, description=description, highlights=highlights or None,
        ))
    return tuple(found.values())
