"""A posting, what the model read in it, and the job the documents are written for."""

from __future__ import annotations

import hashlib
import re
from typing import Final, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class DomainModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)


_PAGES: Final = (
    re.compile(r"https://(?:job-)?boards(?:\.eu)?\.greenhouse\.io/([A-Za-z0-9_-]+)/jobs/([0-9]+)"),
    re.compile(r"https://job-boards\.greenhouse\.io/embed/job_app\?for=([A-Za-z0-9_-]+)&token=([0-9]+)"),
)


class ProviderPosting(DomainModel):
    """One posting of a public Greenhouse board."""

    source_id: str  # board:number
    url: str
    title: str = Field(pattern=r"\S")
    company: str = Field(pattern=r"\S")
    country: str = Field(pattern=r"^[A-Z]{2}$")  # the country it was searched for
    place: str = ""  # where the board says the job is, in its own words

    @property
    def identity(self) -> str:
        """One stored name per job, whichever of its links was read. The shape is that of the first stored keys."""
        board, _, number = self.source_id.partition(":")
        host = f"job-boards{'.eu' if '.eu.' in self.url else ''}.greenhouse.io"
        return (f'{{"company":"{host}/{board}/jobs/{number}?","title":"apply-key",'
                '"location":{"country_code":null,"region":null,"city":"apply-key"}}')

    @property
    def key(self) -> str:
        """The short name its files are stored under."""
        return hashlib.sha256(self.identity.encode()).hexdigest()[:12]

    @model_validator(mode="after")
    def _own_page(self) -> Self:
        """Only Greenhouse's own page of this posting, never an employer URL or a redirect."""
        found = next((match for page in _PAGES if (match := page.fullmatch(self.url))), None)
        if found is None or self.source_id != f"{found[1]}:{found[2]}":
            raise ValueError("invalid_board_url")
        return self


SkipReason = Literal[
    "hard_country", "hard_visa", "hard_clearance", "hard_years", "hard_degree", "skills_below_60", "score_below_50"
]  # fmt: skip


class AskedSkill(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, hide_input_in_errors=True)

    name: str
    shown_by: str = ""  # the candidate's own words that show it


class JobModel(BaseModel):
    """One posting as the model read it for this candidate: what it asks for, and whether to apply."""

    model_config = ConfigDict(extra="ignore", frozen=True, hide_input_in_errors=True)

    requirements: tuple[str, ...] = ()
    duties: tuple[str, ...] = ()
    required_skills: tuple[AskedSkill, ...] = ()
    preferred_skills: tuple[str, ...] = ()
    min_years: float | None = Field(default=None, ge=0)
    countries: tuple[str, ...] = ()
    sponsorship: Literal["offered", "not_offered", ""] = ""
    clearance: Literal["clearance", "citizenship", ""] = ""
    role_years: float | None = Field(default=None, ge=0)  # what the candidate has of the years it asks for
    lacks_degree: bool = False
    other_profession: bool = False
    score: int = Field(default=0, ge=0, le=100)


class Job(DomainModel):
    """A posting with its text and what the model read in it."""

    posting: ProviderPosting
    text: str = Field(min_length=1)
    asks: JobModel = JobModel()
