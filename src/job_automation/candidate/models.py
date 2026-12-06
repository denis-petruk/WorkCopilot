"""Candidate aggregate models for résumé extraction."""

from math import isfinite
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from job_automation.skills.models import CandidateSkill


class Location(BaseModel):
    street_number: int | None = None
    street_name: str | None = None
    apartment: str | None = None
    city: str | None = None
    province: str | None = None
    country_code: str | None = None
    postal_code: str | None = None


class SocialLink(BaseModel):
    link: str
    website_name: str
    purpose: Literal["Portfolio", "Profile", "Social"]


class Outcome(BaseModel):
    numeric: int | float
    change_type: Literal["rise", "decrease", "achieved"]
    skill: str
    evaluation_type: str | None = None
    process: str

    @field_validator("numeric")
    @classmethod
    def _finite_numeric(cls, value: int | float) -> int | float:
        if not isfinite(value):
            raise ValueError("outcome numeric must be finite")
        return value


class Position(BaseModel):
    position_id: str
    title: str
    start: str = ""
    end: str = ""
    employment_type: str | None = None
    location: str = ""
    skills: list[CandidateSkill] = Field(default_factory=list)
    outcomes: list[Outcome] = Field(default_factory=list)
    key_takeaways: list[str] = Field(default_factory=list)


class Employment(BaseModel):
    employment_id: str
    company: str
    positions: list[Position] = Field(default_factory=list)


class Project(BaseModel):
    project_id: str
    name: str
    start: str = ""
    end: str = ""
    link: str | None = None
    skills: list[CandidateSkill] = Field(default_factory=list)
    outcomes: list[Outcome] = Field(default_factory=list)
    key_takeaways: list[str] = Field(default_factory=list)


class Education(BaseModel):
    school: str
    level: str | None = None
    degree: str = ""
    field_of_study: str = ""
    start: str = ""
    end: str = ""


class Credential(BaseModel):
    name: str
    date_achieved: str = ""
    description: str = ""


class Interests(BaseModel):
    items: list[str] = Field(default_factory=list)


class Candidate(BaseModel):
    first_name: str
    middle_name: str | None = None
    last_name: str
    location: Location | None = None
    phone_number: str | None = None
    email: str | None = None
    links: list[SocialLink] = Field(default_factory=list)
    employment: list[Employment] = Field(default_factory=list)
    projects: list[Project] = Field(default_factory=list)
    skills: list[CandidateSkill] = Field(default_factory=list)
    education: list[Education] = Field(default_factory=list)
    credentials: list[Credential] = Field(default_factory=list)
    languages: list[str] = Field(default_factory=list)
    interests: Interests = Field(default_factory=Interests)
