"""The profile in a few lines for matching and search: no name, contact, employer or school."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date, datetime

from job_automation.candidate.domain.models import (
    Candidate,
    Location,
    PersonalInfo,
    Position,
    WorkAuthorization,
    home_country,
)
from job_automation.shared.countries import NAMES, country_code, country_codes, country_name

_NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "six": 6}
_COUNT = rf"(\d{{1,3}}|{'|'.join(_NUMBERS)})[ -](day|week|month)s?"
_NOTICE = re.compile(rf"\bnotice(?: period)?(?: is| of)?\W+{_COUNT}|\b{_COUNT}['’]? notice", re.IGNORECASE)
_BOUND = re.compile(
    r"^\W*non-?compete\b|\b(?:bound by|subject to|under|signed|have) an? (?:[\w-]+ ){0,3}non-?compete",
    re.IGNORECASE | re.MULTILINE,
)
_NO_CONTACT = re.compile(r"\b(?:not|n['’]t) contact (?:my )?(?:current |present )?(?:employer|manager)", re.IGNORECASE)
_SPONSOR = re.compile(
    r"\b(?:requir(?:e|es|ing)|needs?)\b(?: [\w-]+){0,3} sponsorship\b|\bsponsorship (?:is )?(?:required|needed)\b",
    re.IGNORECASE,
)
_DENIED = re.compile(r"\b(?:no|not|never|without)\b|n['’]t\b", re.IGNORECASE)
_CITIZEN = re.compile(r"\b(?:citizenship|nationality|citizen of)\b\W*([^\n|;•]+)|((?:[\w.]+ )?[\w.]+) citizen\b", re.I)


def stated_terms(text: str) -> dict[str, object]:
    """What the résumé states: a notice period, a non-compete, "do not contact my employer", the need for a sponsor."""
    found: dict[str, object] = dict.fromkeys(("notice_days", "bound_by_agreement", "contact_employer", "sponsor_in"))
    if notice := _NOTICE.search(text):
        count, unit = filter(None, notice.groups())
        found["notice_days"] = (int(count) if count.isdigit() else _NUMBERS[count.lower()]) * {
            "day": 1, "week": 7, "month": 30}[unit.lower()]
    if _BOUND.search(text):
        found["bound_by_agreement"] = True
    if _NO_CONTACT.search(text):
        found["contact_employer"] = False
    if lines := [n for n in text.splitlines() if _SPONSOR.search(n) and not _DENIED.search(n)]:
        found["sponsor_in"] = country_codes("\n".join(lines))
    return found


def citizenships(candidate: Candidate) -> list[str]:
    return [country_code(name) for name in (candidate.personal_info.citizenship or "").split(",") if name.strip()]


def right_in(code: str, candidate: Candidate) -> WorkAuthorization:
    """What an older version was told, else a rule: who lives there or is a citizen may work there without a sponsor.

    A résumé that says it needs one wins over living there, never over a citizenship."""
    for entry in candidate.application_profile.confirmed:
        if entry.country_code == code:
            return entry
    citizen, stated = code in citizenships(candidate), candidate.application_profile.sponsor_in
    may = citizen or code == home_country(candidate.personal_info)
    needs = not may or (not citizen and stated is not None and (not stated or code in stated))
    return WorkAuthorization(
        country_code=code, authorized=may, requires_sponsorship=needs, source="assumed", confirmed_at=datetime.min
    )


def rights(candidate: Candidate) -> list[WorkAuthorization]:
    """The right to work in every country the profile says something about."""
    told = (entry.country_code for entry in candidate.application_profile.confirmed)
    codes = dict.fromkeys((home_country(candidate.personal_info), *citizenships(candidate), *told))
    return [right_in(code, candidate) for code in codes if code]


def _by_adjective(text: str) -> list[str]:
    """"Canadian" is Canada when one country starts like that; "American" and "Dominican" say nothing for certain."""
    stems = [re.sub(r"(?:ian|ean|an|ish|ese|n)$", "", word) for word in re.findall(r"[A-Z][a-z]{4,}", text)]
    hits = [[c for c, name in NAMES.items() if name.startswith(stem)] for stem in stems if len(stem) > 3]
    return [found[0] for found in hits if len(found) == 1 and " " not in country_name(found[0])]


def stated_origin(lines: Sequence[str], old: PersonalInfo) -> dict[str, object]:
    """The citizenship and country that the personal lines of a résumé state, for the owner to check."""
    about = [named for line in lines for m in _CITIZEN.finditer(line) if (named := m[1] or m[2])]
    citizen = [c for named in about for c in country_codes(named) or _by_adjective(named)]
    home = {c for line in lines if not _CITIZEN.search(line) for c in country_codes(line)}
    found: dict[str, object] = {}
    if citizen:
        found["citizenship"] = ", ".join(map(country_name, dict.fromkeys(citizen)))
    if len(home) == 1:
        found["location"] = (old.location or Location()).model_copy(update={"country": country_name(*home)})
    return found


def _month(raw: str | None) -> int | None:
    """A date as a count of months; the middle of the year when only that is known."""
    return int(raw[:4]) * 12 + int(raw[5:7] or 7) - 1 if raw else None


def months_worked(positions: Sequence[Position], today: date) -> int | None:
    """Months worked, with jobs held at the same time counted once; None when no job has dates."""
    now, spans = today.year * 12 + today.month - 1, list[tuple[int, int]]()
    for position in positions:
        start, end = _month(position.start_date), now if position.is_current else _month(position.end_date)
        if start is not None and end is not None:
            spans.append((start, end))
    if not spans:
        return None
    total = reached = 0
    for start, end in sorted(spans):
        total += max(0, end - max(start, reached))
        reached = max(reached, end)
    return total


def facts_for_matching(candidate: Candidate, today: date) -> list[str]:
    facts = []
    for position in (p for employer in candidate.employment for p in employer.positions):
        months = months_worked([position], today)
        facts.append(f"Held: {position.title}" + (f", {months / 12:.1f} years" if months is not None else ""))
    total = months_worked([p for employer in candidate.employment for p in employer.positions], today)
    facts += [f"All work together: {total / 12:.1f} years"] if total is not None else []
    for school in candidate.education:
        name = ", ".join(dict.fromkeys(p for p in (school.credential, school.program) if p))
        facts.append(f"Education: {name}" + (" (not finished)" if school.end_date_status == "expected" else ""))
    facts += [f"Certificate: {credential.name}" for credential in candidate.credentials]
    return [*facts, "Skills: " + ", ".join(skill.name for skill in candidate.skills)]
