"""Candidate identity, confirmed facts, and readiness invariants."""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import date, datetime
from typing import Annotated, Final, Literal, Self
from urllib.parse import urlparse

import pycountry
from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator

from job_automation.candidate.domain.dates import (
    EducationEndStatus,
    PartialDateStr,
    parse_iso_partial_date,
)
from job_automation.shared.errors import CandidateInvariantError, CandidateNotReadyError
from job_automation.skills.domain.models import CandidateSkill, ClosedModel

NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
_PERSON_NAME = re.compile(r"[^\W\d_](?:[^\W\d_]|[ '\u2019.\-])*")


def plausible_person_name(value: str | None) -> bool:
    """Letters, spaces, hyphens, apostrophes and dots only: rejects pasted commands, paths and numbers."""
    text = (value or "").strip()
    return 0 < len(text) <= 60 and _PERSON_NAME.fullmatch(text) is not None
SchemaVersion = Literal[3]
IntakeStatus = Literal["draft", "in_review", "ready"]
_PROSE_MARKERS = ".!?;"


def is_prose_employment_type(value: str) -> bool:
    """Detect a sentence that a model placed in the short employment-type label."""
    stripped = value.strip()
    return len(stripped) > 40 or len(stripped.split()) > 4 or any(char in stripped for char in _PROSE_MARKERS)


def is_http_url(value: str) -> bool:
    """Require an absolute HTTP(S) URL for every stored link."""
    parsed = urlparse(value.strip())
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


class CandidateModel(ClosedModel):
    """A stored candidate value: unknown fields are refused and input is never echoed."""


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
    preferred_name: NonBlank | None = None
    location: Location | None = None
    phone_number: str | None = None
    email: str | None = None
    date_of_birth: date | None = None

    @field_validator("email")
    @classmethod
    def _valid_email(cls, value: str | None) -> str | None:
        if value is not None and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value):
            raise CandidateInvariantError("personal_info.email:invalid_syntax")
        return value

    @field_validator("date_of_birth")
    @classmethod
    def _valid_birth_date(cls, value: date | None) -> date | None:
        if value is not None and value < date(1900, 1, 1):
            raise CandidateInvariantError("personal_info.date_of_birth:out_of_range")
        return value


class WorkAuthorization(CandidateModel):
    country_code: str
    authorized: bool
    requires_sponsorship: bool | None = None
    authorization_type: str | None = None
    valid_until: PartialDateStr | None = None
    source: Literal["human_confirmed", "resume_default"] = "human_confirmed"
    confirmed_at: datetime

    @field_validator("country_code")
    @classmethod
    def _iso_country(cls, value: str) -> str:
        code = value.strip().upper()
        if pycountry.countries.get(alpha_2=code) is None:
            raise CandidateInvariantError("work_authorization.country_code:invalid_iso_code")
        return code


class ApplicationProfile(CandidateModel):
    work_authorizations: list[WorkAuthorization] = Field(default_factory=list)
    notice_period_days: int = Field(default=0, ge=0)
    available_from: PartialDateStr | None = None
    pronouns: str | None = None

    @field_validator("work_authorizations")
    @classmethod
    def _country_scope(cls, value: list[WorkAuthorization]) -> list[WorkAuthorization]:
        if len({entry.country_code for entry in value}) != len(value):
            raise CandidateInvariantError("application_profile.work_authorizations:duplicate_country")
        return value


class Link(CandidateModel):
    link_id: NonBlank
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
        if not parse_iso_partial_date(self.start_date).precedes_or_equals(parse_iso_partial_date(self.end_date)):
            raise CandidateInvariantError("date_range:invalid_order")
        return self


PositionLocation = Literal["remote"] | Location


class Position(_DatedRange):
    position_id: NonBlank
    title: NonBlank
    employment_type: str | None = None
    location: PositionLocation | None = None
    is_current: bool | None = None
    highlights: list[str] = Field(default_factory=list)

    @field_validator("employment_type")
    @classmethod
    def _concise_employment_type(cls, value: str | None) -> str | None:
        if value is not None and is_prose_employment_type(value):
            raise CandidateInvariantError("position.employment_type:invalid_prose")
        return value

    @model_validator(mode="after")
    def _current_has_no_end(self) -> Self:
        if self.end_date is not None and self.is_current is not False:
            raise CandidateInvariantError("position.is_current:end_date_conflict")
        return self


class Employment(CandidateModel):
    employment_id: NonBlank
    company: NonBlank
    positions: list[Position] = Field(default_factory=list)


class Project(CandidateModel):
    project_id: NonBlank
    name: NonBlank
    description: str | None = None
    highlights: list[str] = Field(default_factory=list)
    links: list[Link] = Field(default_factory=list)
    tech_stack: str | None = None  # D8; no schema_version bump (stays 3)


class Education(_DatedRange):
    education_id: NonBlank
    institution: NonBlank
    program: str | None = None
    credential: str | None = None
    location: str | None = None
    end_date_status: EducationEndStatus | None = None
    coursework: list[str] = Field(default_factory=list)


class Credential(CandidateModel):
    credential_id: NonBlank
    name: NonBlank
    issuer: str | None = None
    date: PartialDateStr | None = None
    description: str | None = None


class Language(CandidateModel):
    language_id: NonBlank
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
    reviewed_resume_sha256: str | None = None  # of the lines the owner approved at the last load
    extraction_version: str | None = None  # the reading that built the résumé entries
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
    interests: list[str] = Field(default_factory=list)
    confirmed_fields: frozenset[str] = frozenset()
    confirmed_at: datetime | None = None

    @property
    def needs_resume_review(self) -> bool:
        """A résumé was loaded by a version that could keep lines the owner never saw."""
        was_read = self.master_artifact_id is not None or any((
            any(employer.positions for employer in self.employment), self.projects, self.education, self.credentials,
            self.skills, self.interests, self.professional_summary,
        ))  # fmt: skip
        return was_read and self.send_review_version < SEND_REVIEW_VERSION

    @property
    def review_stamp(self) -> str:
        """Which checked résumé a document is written from."""
        return f"{self.send_review_version}:{self.reviewed_resume_sha256 or ''}"

    @model_validator(mode="after")
    def _valid_entity_references(self) -> Self:
        held = {
            "position_ids": [p.position_id for e in self.employment for p in e.positions],
            "project_ids": [p.project_id for p in self.projects],
            "education_ids": [e.education_id for e in self.education],
            "credential_ids": [c.credential_id for c in self.credentials],
        }
        links = [*self.links, *(link for project in self.projects for link in project.links)]
        ids = [
            *(i for group in held.values() for i in group), *(e.employment_id for e in self.employment),
            *(s.candidate_skill_id for s in self.skills), *(x.language_id for x in self.languages),
            *(link.link_id for link in links),
        ]  # fmt: skip
        if len(set(ids)) != len(ids):
            raise CandidateInvariantError("candidate.entities:duplicate_id")
        for skill in self.skills:
            for field, known in held.items():
                linked: list[str] = getattr(skill, field)
                if len(set(linked)) != len(linked) or not set(linked) <= set(known):
                    raise CandidateInvariantError("candidate.skills:invalid_entity_reference")
        return self

    def missing_required_fields(self) -> tuple[str, ...]:
        facts = self.personal_info
        return tuple(
            key
            for key, value in (
                ("personal_info.first_name", facts.first_name),
                ("personal_info.last_name", facts.last_name),
                ("personal_info.location.country", facts.location.country if facts.location else None),
            )
            if not value
        )

    def confirm_ready(self, now: datetime) -> Candidate:
        """The owner has checked the profile: a résumé was read and the required facts are there."""
        if self.intake_status == "draft" or self.missing_required_fields():
            raise CandidateNotReadyError("candidate:review_incomplete")
        fields = frozenset({*self.confirmed_fields, *populated_paths(self.personal_info, "personal_info")})
        return self.model_copy(update={"intake_status": "ready", "confirmed_at": now, "confirmed_fields": fields})


def populated_paths(model: BaseModel, prefix: str) -> Iterator[str]:
    for name in type(model).model_fields:
        value: object = getattr(model, name)
        if value is None or value == "":
            continue
        key = f"{prefix}.{name}"
        if isinstance(value, Location):
            yield from populated_paths(value, key)
        else:
            yield key
