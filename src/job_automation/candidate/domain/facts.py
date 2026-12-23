"""The profile in a few lines for matching and search: no name, contact, employer or school."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from job_automation.candidate.domain.dates import parse_partial_date
from job_automation.candidate.domain.models import Candidate, Position


def _month(raw: str | None) -> int | None:
    """A date as a count of months; the middle of the year when only that is known."""
    at = parse_partial_date(raw)
    return at.year * 12 + (at.month or 7) - 1 if at.year else None


def _months(positions: Sequence[Position], today: date) -> int | None:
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


def total_experience_months(candidate: Candidate, *, reference_date: date) -> int | None:
    return _months([p for employer in candidate.employment for p in employer.positions], reference_date)


def facts_for_matching(candidate: Candidate, today: date) -> list[str]:
    facts = []
    for position in (p for employer in candidate.employment for p in employer.positions):
        months = _months([position], today)
        facts.append(f"Held: {position.title}" + (f", about {round(months / 12)} years" if months is not None else ""))
    total = total_experience_months(candidate, reference_date=today)
    facts += [f"All work together: about {round(total / 12)} years"] if total is not None else []
    for school in candidate.education:
        name = ", ".join(dict.fromkeys(p for p in (school.credential, school.program) if p))
        facts.append(f"Education: {name}" + (" (not finished)" if school.end_date_status == "expected" else ""))
    facts += [f"Certificate: {credential.name}" for credential in candidate.credentials]
    return [*facts, "Skills: " + ", ".join(skill.name for skill in candidate.skills)]
