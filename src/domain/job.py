"""Job opportunity domain models."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from typing import Any, Literal, get_args

from pydantic import BaseModel, Field


class Compensation(BaseModel):
    """Salary or hourly compensation range stated in a job posting."""

    minimum: float | None = None
    maximum: float | None = None
    currency: Literal["CAD", "USD"] | None = None
    interval: Literal["hourly", "monthly", "yearly"] | None = None

    def max_or_target(
        self,
        interval: Literal["hourly", "monthly", "yearly"] | None = None,
    ) -> float | None:
        """Return maximum (or minimum) compensation, converted to `interval` via 2080 hr/yr and 12 mo/yr."""
        target = self.maximum if self.maximum is not None else self.minimum
        if target is None:
            return None
        amount = float(target)
        if interval is None or self.interval is None or interval == self.interval:
            return round(amount, 2)
        if self.interval == "hourly":
            yearly = amount * 2080.0
        elif self.interval == "monthly":
            yearly = amount * 12.0
        else:
            yearly = amount
        if interval == "hourly":
            return round(yearly / 2080.0, 2)
        if interval == "monthly":
            return round(yearly / 12.0, 2)
        return round(yearly, 2)


from domain.candidate import (  # noqa: E402
    CanadianProvince,
    CountryCode,
    EducationLevel,
    EmploymentType,
    Location,
    Seniority,
    USState,
    WorkMode,
)
from domain.text import extract_compensation_spread, extract_job_url  # noqa: E402

_CA_PROVINCES = frozenset(get_args(CanadianProvince))
_US_STATES = frozenset(get_args(USState))
_MIN_YEARS_RE = re.compile(
    r"\b(\d+(?:\.\d+)?)\+?\s*(?:-\s*\d+\s*|to\s*\d+\s*)?years?\s+(?:of\s+)?(?:relevant\s+|professional\s+|industry\s+)?experience\b",
    re.IGNORECASE,
)
_EMP_TYPE_MAP: dict[str, EmploymentType] = {
    "fulltime": "Full-time",
    "full-time": "Full-time",
    "full time": "Full-time",
    "parttime": "Part-time",
    "part-time": "Part-time",
    "part time": "Part-time",
    "contract": "Contract",
    "temporary": "Temporary",
    "seasonal": "Seasonal",
    "casual": "Casual",
    "per diem": "Per Diem",
    "apprenticeship": "Apprenticeship",
    "internship": "Internship",
    "intern": "Internship",
    "co-op": "Co-op",
    "coop": "Co-op",
    "freelance": "Freelance",
}


def _clean_str(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, float) and math.isnan(val):
        return ""
    return " ".join(str(val).split())


def _clean_str_list(val: Any) -> list[str]:
    if not isinstance(val, Sequence) or isinstance(val, (str, bytes)):
        return []
    return [s for item in val if (s := _clean_str(item))]


def _parse_posting_location(raw: Any) -> Location | None:
    if isinstance(raw, Location):
        return raw
    if isinstance(raw, Mapping):
        return Location.model_validate(dict(raw))
    loc_str = _clean_str(raw)
    if not loc_str:
        return None
    parts = [p.strip() for p in loc_str.split(",") if p.strip()]
    city = parts[0] if parts else None
    province: CanadianProvince | USState | None = None
    country: CountryCode | None = None
    if len(parts) >= 2:
        reg = parts[1].upper()
        if reg in _CA_PROVINCES:
            province = reg  # type: ignore[assignment]
            country = "CA"
        elif reg in _US_STATES:
            province = reg  # type: ignore[assignment]
            country = "US"
    if len(parts) >= 3 and country is None:
        c_tok = parts[2].upper()
        if c_tok in {"CA", "CAN", "CANADA"}:
            country = "CA"
        elif c_tok in {"US", "USA", "UNITED STATES"}:
            country = "US"
    if not city and province is None and country is None:
        return None
    return Location(city=city, province=province, country_code=country)


def _infer_posting_seniority(title: str, raw_level: str) -> Seniority | None:
    probe = f"{title} {raw_level}".casefold()
    if re.search(r"\b(?:intern|internship|co-?op|practicum)\b", probe):
        return "Intern"
    if re.search(r"\b(?:entry[- ]level|new grad|graduate|early career)\b", probe):
        return "Entry"
    if re.search(r"\b(?:junior|jr\.?)\b", probe):
        return "Junior"
    if re.search(r"\b(?:lead|principal|director|architect|vp|chief)\b", probe):
        return "Lead"
    if re.search(r"\b(?:senior|sr\.?|staff)\b", probe):
        return "Senior"
    if re.search(r"\b(?:mid[- ]level|intermediate)\b", probe):
        return "Mid"
    return None


def _parse_posting_compensation(posting: Mapping[str, Any]) -> Compensation | None:
    comp_raw = posting.get("compensation")
    if isinstance(comp_raw, Compensation):
        return comp_raw
    if isinstance(comp_raw, Mapping):
        return Compensation.model_validate(dict(comp_raw))
    min_amt = posting.get("min_amount")
    max_amt = posting.get("max_amount")
    if min_amt is not None or max_amt is not None:
        lo = float(min_amt) if isinstance(min_amt, (int, float)) and not math.isnan(float(min_amt)) else None
        hi = float(max_amt) if isinstance(max_amt, (int, float)) and not math.isnan(float(max_amt)) else None
        if lo is not None or hi is not None:
            curr_raw = _clean_str(posting.get("currency")).upper()
            currency: Literal["CAD", "USD"] | None = curr_raw if curr_raw in {"CAD", "USD"} else None  # type: ignore[assignment]
            iv_raw = _clean_str(posting.get("interval")).casefold()
            interval: Literal["hourly", "monthly", "yearly"] | None = (
                iv_raw if iv_raw in {"hourly", "monthly", "yearly"} else None  # type: ignore[assignment]
            )
            return Compensation(minimum=lo, maximum=hi, currency=currency, interval=interval)
    return None


class Job(BaseModel):
    """Structured job opportunity aligned with Candidate for matching and tailoring."""

    title: str = Field(min_length=1)
    company: str = Field(min_length=1)
    seniority: Seniority | None = None
    employment_type: EmploymentType | None = None
    work_mode: WorkMode | None = None
    is_remote: bool = False
    start_term: str | None = None
    location: Location | None = None
    compensation: Compensation | None = None
    required_skills: list[str] = Field(default_factory=list)
    preferred_skills: list[str] = Field(default_factory=list)
    min_years_experience: float | None = None
    education_required: EducationLevel | None = None
    education_fields: list[str] = Field(default_factory=list)
    certifications: list[str] = Field(default_factory=list)
    alternative_qualifications: list[str] = Field(
        default_factory=list,
        description="Original OR/alternative requirement clauses when either of multiple credentials is accepted.",
    )
    languages: list[str] = Field(default_factory=list)
    company_summary: str = ""
    company_values: list[str] = Field(default_factory=list)
    responsibilities: list[str] = Field(default_factory=list)
    job_url: str | None = None

    def with_inferred_compensation(self, jd_text: str) -> Job:
        """Populate `compensation` deterministically from `jd_text` when missing on the Job."""
        if self.compensation is not None and (
            self.compensation.maximum is not None or self.compensation.minimum is not None
        ):
            return self
        inferred = extract_compensation_spread(jd_text)
        if inferred is None:
            return self
        return self.model_copy(update={"compensation": inferred})

    @classmethod
    def from_posting(cls, *, posting: Mapping[str, Any]) -> Job:
        """Deterministically map a raw job posting dictionary to a `Job`."""
        title = _clean_str(posting.get("title") or posting.get("job_title"))
        if not title:
            raise ValueError("Job posting is missing a non-empty title.")
        company = _clean_str(posting.get("company") or posting.get("company_name") or posting.get("employer"))
        if not company:
            company = "Unknown Company"

        description = _clean_str(posting.get("description"))
        job_url = extract_job_url(posting)
        location = _parse_posting_location(posting.get("location"))

        raw_remote = posting.get("is_remote")
        is_remote = bool(raw_remote) if isinstance(raw_remote, bool) else _clean_str(raw_remote).casefold() == "true"
        work_mode_raw = _clean_str(posting.get("work_mode")).capitalize()
        work_mode: WorkMode | None = (
            work_mode_raw if work_mode_raw in {"Remote", "Hybrid", "Onsite"} else None  # type: ignore[assignment]
        )
        probe_mode = f"{title} {_clean_str(posting.get('location'))}".casefold()
        if not is_remote and ("remote" in probe_mode or work_mode == "Remote"):
            is_remote = True
        if work_mode is None:
            if is_remote:
                work_mode = "Remote"
            elif "hybrid" in probe_mode:
                work_mode = "Hybrid"
            elif "onsite" in probe_mode or "on-site" in probe_mode:
                work_mode = "Onsite"

        emp_raw = _clean_str(posting.get("employment_type") or posting.get("job_type")).casefold()
        employment_type = _EMP_TYPE_MAP.get(emp_raw)

        seniority_raw = _clean_str(posting.get("seniority")).capitalize()
        seniority: Seniority | None = (
            seniority_raw
            if seniority_raw in {"Intern", "Entry", "Junior", "Mid", "Senior", "Lead"}
            else _infer_posting_seniority(title, _clean_str(posting.get("job_level")))
        )  # type: ignore[assignment]

        years_matches = [float(m.group(1)) for m in _MIN_YEARS_RE.finditer(description)] if description else []
        min_years = posting.get("min_years_experience")
        min_years_val = (
            float(min_years)
            if isinstance(min_years, (int, float))
            else (min(years_matches) if years_matches else None)
        )

        job = cls(
            title=title,
            company=company,
            seniority=seniority,
            employment_type=employment_type,
            work_mode=work_mode,
            is_remote=is_remote,
            start_term=_clean_str(posting.get("start_term")) or None,
            location=location,
            compensation=_parse_posting_compensation(posting),
            required_skills=_clean_str_list(posting.get("required_skills")),
            preferred_skills=_clean_str_list(posting.get("preferred_skills")),
            min_years_experience=min_years_val,
            education_required=posting.get("education_required"),
            education_fields=_clean_str_list(posting.get("education_fields")),
            certifications=_clean_str_list(posting.get("certifications")),
            alternative_qualifications=_clean_str_list(posting.get("alternative_qualifications")),
            languages=_clean_str_list(posting.get("languages")),
            company_summary=_clean_str(posting.get("company_summary")),
            company_values=_clean_str_list(posting.get("company_values")),
            responsibilities=_clean_str_list(posting.get("responsibilities")),
            job_url=job_url,
        )
        return job.with_inferred_compensation(description) if description else job
