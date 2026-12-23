"""Partial dates: ISO text as precise as the résumé states it, "2024", "2024-02" or "2024-02-29"."""

from __future__ import annotations

import re
from datetime import date
from typing import Annotated, Literal

from pydantic import AfterValidator

from job_automation.shared.errors import CandidateInvariantError

EducationEndStatus = Literal["completed", "expected"]
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_NAMED = re.compile(r"([a-z]{3})[a-z]*\.?\s+(\d{4})", re.IGNORECASE)
_NUMERIC = re.compile(r"(\d\d?)[./](\d{4})")
_ISO = re.compile(r"(\d{4})(?:-(\d\d)(?:-(\d\d))?)?")


def iso_date(raw: str | None) -> str | None:
    """``raw`` as an ISO partial date; None when it is not a date of the calendar."""
    value = (raw or "").strip()
    if (named := _NAMED.fullmatch(value)) and (month := named[1].casefold()) in _MONTHS:
        value = f"{named[2]}-{_MONTHS.index(month) + 1:02d}"
    elif numeric := _NUMERIC.fullmatch(value):
        value = f"{numeric[2]}-{int(numeric[1]):02d}"
    if not (found := _ISO.fullmatch(value)) or not 1900 <= int(found[1]) <= 2100:
        return None
    try:
        date(int(found[1]), int(found[2] or 1), int(found[3] or 1))
    except ValueError:
        return None
    return value


def in_order(start: str | None, end: str | None) -> bool:
    """False only when the part both dates state puts the start after the end."""
    shared = min(len(start or ""), len(end or ""))
    return not (start and end) or start[:shared] <= end[:shared]


def _valid(value: str) -> str:
    if (found := iso_date(value)) is None:
        raise CandidateInvariantError("partial_date:invalid_iso_date")
    return found


PartialDateStr = Annotated[str, AfterValidator(_valid)]
