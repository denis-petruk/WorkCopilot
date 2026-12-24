"""Candidate identity, confirmed facts, and readiness invariants."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated, Final, Literal, Self
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from job_automation.candidate.domain.dates import EducationEndStatus, PartialDateStr, in_order
from job_automation.shared.countries import country_code
from job_automation.shared.errors import CandidateInvariantError, CandidateNotReadyError

NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
_PERSON_NAME = re.compile(r"[^\W\d_](?:[^\W\d_]|[ '\u2019.\-])*")


def plausible_person_name(value: str | None) -> bool:
    """Letters, spaces, hyphens, apostrophes and dots only: rejects pasted commands, paths and numbers."""
    text = (value or "").strip()
    return 0 < len(text) <= 60 and _PERSON_NAME.fullmatch(text) is not None
SchemaVersion = Literal[3]
IntakeStatus = Literal["draft", "in_review", "ready"]


def is_http_url(value: str) -> bool:
    """Require an absolute HTTP(S) URL for every stored link."""
    parsed = urlparse(value.strip())
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


class CandidateModel(BaseModel):
    """A stored candidate value: fields that an older version wrote are ignored, and input is never echoed."""

    model_config = ConfigDict(extra="ignore", hide_input_in_errors=True)


class Location(CandidateModel):
    street: str | None = None
    unit: str | None = None
    city: str | None = None
    region: str | None = None
    postal_code: str | None = None
    country: NonBlank | None = None


class PersonalInfo(CandidateModel):
    first_name: NonBlank | None = None
    middle_name: str | None = None
    last_name: NonBlank | None = None
    location: Location | None = None
    phone_number: str | None = None
    email: str | None = None
    citizenship: str | None = None  # country names, comma-separated; for code only, never in a request

    @field_validator("email")
    @classmethod
    def _valid_email(cls, value: str | None) -> str | None:
        if value is not None and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value):
            raise CandidateInvariantError("personal_info.email:invalid_syntax")
        return value


def home_country(info: PersonalInfo) -> str:
    """The code of the country they live in, or ""."""
    return country_code((info.location and info.location.country) or "")


class WorkAuthorization(CandidateModel):
    country_code: str
    authorized: bool
    requires_sponsorship: bool | None = None
    source: Literal["human_confirmed", "resume_default", "assumed"] = "human_confirmed"
    confirmed_at: datetime


class ApplicationProfile(CandidateModel):
    work_authorizations: list[WorkAuthorization] = Field(default_factory=list)
    # what the résumé states, read by code; None when it says nothing
    notice_days: int | None = None
    bound_by_agreement: bool | None = None
    contact_employer: bool | None = None
    sponsor_in: list[str] | None = None  # needs a sponsor in these countries; [] is where they live

    @property
    def confirmed(self) -> list[WorkAuthorization]:
        """What an older version asked the owner. Its own guesses, ``resume_default``, are never used."""
        return [entry for entry in self.work_authorizations if entry.source == "human_confirmed"]


class Link(CandidateModel):
    type: NonBlank
    url: NonBlank

    @field_validator("url")
    @classmethod
    def _http_url(cls, value: str) -> str:
        if not is_http_url(value):
            raise CandidateInvariantError("link.url:invalid_scheme")
        return value.strip()


class _DatedRange(CandidateModel):
    start_date: PartialDateStr | None = None
    end_date: PartialDateStr | None = None

    @model_validator(mode="after")
    def _chronological(self) -> Self:
        if not in_order(self.start_date, self.end_date):
            raise CandidateInvariantError("date_range:invalid_order")
        return self


PositionLocation = Literal["remote"] | Location


class Position(_DatedRange):
    title: NonBlank
    employment_type: str | None = None
    location: PositionLocation | None = None
    is_current: bool | None = None
    highlights: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _current_has_no_end(self) -> Self:
        if self.end_date is not None and self.is_current is not False:
            raise CandidateInvariantError("position.is_current:end_date_conflict")
        return self


class Employment(CandidateModel):
    company: NonBlank
    positions: list[Position] = Field(default_factory=list)


class Project(CandidateModel):
    name: NonBlank
    description: str | None = None
    highlights: list[str] = Field(default_factory=list)
    links: list[Link] = Field(default_factory=list)
    tech_stack: str | None = None


class Education(_DatedRange):
    institution: NonBlank
    program: str | None = None
    credential: str | None = None
    location: str | None = None
    end_date_status: EducationEndStatus | None = None
    coursework: list[str] = Field(default_factory=list)


class Credential(CandidateModel):
    name: NonBlank
    issuer: str | None = None
    date: PartialDateStr | None = None
    description: str | None = None


class CandidateSkill(CandidateModel):
    name: NonBlank
    source_category: str | None = None


class Language(CandidateModel):
    name: NonBlank
    proficiency: str | None = None


# Raised when what may be read from a résumé gets stricter: an older profile is reviewed again before a model call.
SEND_REVIEW_VERSION: Final = 2


class Candidate(CandidateModel):
    candidate_id: NonBlank
    schema_version: SchemaVersion = 3
    revision: int = Field(default=0, ge=0)
    intake_status: IntakeStatus = "draft"
    master_artifact_id: str | None = None  # only in a profile whose résumé file an older version stored
    send_review_version: int = 0
    private_line_hashes: frozenset[str] = frozenset()  # lines the owner marked, pre-marked on the next load
    personal_info: PersonalInfo = Field(default_factory=PersonalInfo)
    application_profile: ApplicationProfile = Field(default_factory=ApplicationProfile)
    professional_summary: str | None = None
    links: list[Link] = Field(default_factory=list)
    employment: list[Employment] = Field(default_factory=list)
    projects: list[Project] = Field(default_factory=list)
    skills: list[CandidateSkill] = Field(default_factory=list)
    education: list[Education] = Field(default_factory=list)
    credentials: list[Credential] = Field(default_factory=list)
    languages: list[Language] = Field(default_factory=list)
    confirmed_at: datetime | None = None

    @property
    def needs_resume_review(self) -> bool:
        """A résumé was loaded by a version that could keep lines the owner never saw."""
        was_read = any((
            any(employer.positions for employer in self.employment), self.projects, self.education, self.credentials,
            self.skills, self.professional_summary,
        ))  # fmt: skip
        return was_read and self.send_review_version < SEND_REVIEW_VERSION

    def confirm_ready(self, now: datetime) -> Candidate:
        """The owner has checked the profile: a résumé was read and the required facts are there."""
        info = self.personal_info
        named = info.first_name and info.last_name and info.location and info.location.country
        if self.intake_status == "draft" or not named:
            raise CandidateNotReadyError("candidate:review_incomplete")
        return self.model_copy(update={"intake_status": "ready", "confirmed_at": now})
