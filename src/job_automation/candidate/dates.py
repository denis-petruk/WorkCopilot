"""Partial dates and elapsed-month bounds that preserve known precision."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)

from job_automation.shared.errors import CandidateInvariantError

PartialDateKind = Literal["year", "year_month", "full_date", "ongoing", "unknown"]
EducationEndStatus = Literal["completed", "expected"]
_MONTH_NAMES = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_NAMED_DATE = re.compile(
    r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|"
    r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?\s+([0-9]{4})",
    re.IGNORECASE,
)
_NUMERIC_DATE = re.compile(r"([0-9]{4})(?:-([0-9]{2})(?:-([0-9]{2}))?)?")
_EXPECTED_PREFIX = re.compile(r"expected\b[\s:,-]*", re.IGNORECASE)


class PartialDate(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, hide_input_in_errors=True)

    kind: PartialDateKind = "unknown"
    year: int | None = Field(default=None, ge=1900, le=2100)
    month: int | None = Field(default=None, ge=1, le=12)
    day: int | None = Field(default=None, ge=1, le=31)

    @model_validator(mode="after")
    def _validate_precision(self) -> Self:
        expected = {"year": 1, "year_month": 2, "full_date": 3}.get(self.kind, 0)
        actual = tuple(value is not None for value in (self.year, self.month, self.day))
        if actual != tuple(index < expected for index in range(3)):
            raise CandidateInvariantError("partial_date:invalid_precision")
        if self.year is not None and self.month is not None and self.day is not None:
            try:
                date(self.year, self.month, self.day)
            except ValueError:
                raise CandidateInvariantError("partial_date:invalid_calendar_date") from None
        return self

    def normalized_key(self) -> str:
        if self.year is None:
            return self.kind
        return format_partial_date(self) or self.kind

    def month_range(self, reference_date: date) -> tuple[tuple[int, int], tuple[int, int]] | None:
        if self.kind == "ongoing":
            month = reference_date.year, reference_date.month
            return month, month
        if self.year is None:
            return None
        if self.month is None:
            return (self.year, 1), (self.year, 12)
        return (self.year, self.month), (self.year, self.month)

    def precedes_or_equals(self, other: PartialDate) -> bool:
        if self.kind == "ongoing":
            raise CandidateInvariantError("partial_date:ongoing_start")
        if self.year is None or other.year is None:
            return True
        for first, second in ((self.year, other.year), (self.month, other.month), (self.day, other.day)):
            if first is None or second is None:
                break
            if first != second:
                return first < second
        return True


def parse_partial_date(raw: str | None) -> PartialDate:
    value = raw.strip() if raw else ""
    if value.casefold() in {"present", "current"}:
        return PartialDate(kind="ongoing")
    if match := _NAMED_DATE.fullmatch(value):
        month = _MONTH_NAMES.index(match[1][:3].lower()) + 1
        return PartialDate(kind="year_month", year=int(match[2]), month=month)
    if match := _NUMERIC_DATE.fullmatch(value):
        year = int(match[1])
        if match[3]:
            return PartialDate(kind="full_date", year=year, month=int(match[2]), day=int(match[3]))
        if match[2]:
            return PartialDate(kind="year_month", year=year, month=int(match[2]))
        return PartialDate(kind="year", year=year)
    return PartialDate()


def format_partial_date(value: PartialDate) -> str | None:
    """Render a known partial date as the owner-facing ISO string (``ongoing`` has no ISO form)."""
    if value.kind in {"ongoing", "unknown"} or value.year is None:
        return None
    key = f"{value.year:04d}"
    if value.month is not None:
        key += f"-{value.month:02d}"
    if value.day is not None:
        key += f"-{value.day:02d}"
    return key


def parse_iso_partial_date(value: str | None) -> PartialDate:
    """Parse a stored ISO partial date; an absent or unknown value stays unknown."""
    raw = (value or "").strip()
    if not raw:
        return PartialDate()
    parsed = parse_partial_date(raw)
    if parsed.year is None:
        raise CandidateInvariantError("partial_date:invalid_iso_date")
    return parsed


def _valid_partial_date(value: str) -> str:
    try:
        parsed = parse_partial_date(value)
    except ValidationError:
        raise CandidateInvariantError("partial_date:invalid_iso_date") from None
    formatted = format_partial_date(parsed)
    if formatted is None:
        raise CandidateInvariantError("partial_date:invalid_iso_date")
    return formatted


PartialDateStr = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=4),
    AfterValidator(_valid_partial_date),
]


def parse_education_end_date(raw: str | None) -> tuple[str | None, EducationEndStatus | None]:
    """Parse an education end date, recognizing an explicitly expected completion."""
    value = raw.strip() if raw else ""
    if not value:
        return None, None
    expected_match = _EXPECTED_PREFIX.match(value)
    expected = expected_match is not None
    if expected_match is not None:
        value = value[expected_match.end():].strip()
    if value.casefold() in {"present", "current"}:
        return None, None
    parsed = parse_partial_date(value)
    formatted = format_partial_date(parsed)
    if formatted is None:
        return None, None
    return formatted, "expected" if expected else "completed"


@dataclass(frozen=True, slots=True)
class ExperienceBounds:
    min_months: int | None
    max_months: int | None
    has_unknown: bool = False
    has_coarse_year_only: bool = False

    @property
    def exact_months(self) -> int | None:
        if self.has_coarse_year_only or self.has_unknown or self.min_months != self.max_months:
            return None
        return self.min_months


def _elapsed_union(intervals: list[tuple[tuple[int, int], tuple[int, int]]]) -> int:
    total = 0
    frontier = 0
    for (start_year, start_month), (end_year, end_month) in sorted(intervals):
        start = start_year * 12 + start_month
        end = end_year * 12 + end_month
        total += max(0, end - max(start, frontier))
        frontier = max(frontier, end)
    return total


def calculate_experience_bounds(
    intervals: Sequence[tuple[PartialDate, PartialDate]], *, reference_date: date,
) -> ExperienceBounds:
    lower: list[tuple[tuple[int, int], tuple[int, int]]] = []
    upper: list[tuple[tuple[int, int], tuple[int, int]]] = []
    has_unknown = has_coarse = False
    for start, end in intervals:
        if not start.precedes_or_equals(end):
            raise CandidateInvariantError("partial_date:reversed_interval")
        start_range = start.month_range(reference_date)
        end_range = end.month_range(reference_date)
        has_coarse |= start.kind == "year" or end.kind == "year"
        if start_range is None or end_range is None:
            has_unknown = True
            continue
        lower.append((start_range[1], end_range[0]))
        upper.append((start_range[0], end_range[1]))
    minimum = _elapsed_union(lower) if lower or not has_unknown else None
    maximum = None if has_unknown else _elapsed_union(upper)
    return ExperienceBounds(minimum, maximum, has_unknown, has_coarse)
