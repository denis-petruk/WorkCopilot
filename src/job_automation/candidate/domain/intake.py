"""What the model's reading of a résumé looks like."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, ValidationError

from job_automation.candidate.domain.dates import EducationEndStatus
from job_automation.candidate.domain.models import NonBlank

# Bump when the prompt, the check or the mapping changes: the same file is then read again.
RESUME_EXTRACTION_VERSION = "resume-extraction-v21"


class _Read(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True, hide_input_in_errors=True)


class ExtractedSkill(_Read):
    name: NonBlank
    source_category: str | None = None


class ExtractedLink(_Read):
    type: NonBlank
    url: NonBlank


class _Entry(_Read):
    skills: list[NonBlank] = []


class ExtractedExperience(_Entry):
    company: NonBlank
    title: NonBlank
    location: str | None = None
    employment_type: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    highlights: list[str] = []


class ExtractedProject(_Entry):
    name: NonBlank
    description: str | None = None
    highlights: list[str] = []
    links: list[ExtractedLink] = []


class ExtractedEducation(_Entry):
    institution: NonBlank
    program: str | None = None
    credential: str | None = None
    location: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    end_date_status: EducationEndStatus | None = None
    coursework: list[str] = []


class ExtractedCredential(_Read):
    name: NonBlank
    issuer: str | None = None
    date: str | None = None
    description: str | None = None


class ExtractedLanguage(_Read):
    name: NonBlank
    proficiency: str | None = None


class ExtractedResume(_Read):
    location_country: str | None = None
    professional_summary: str | None = None
    experience: list[ExtractedExperience] = []
    projects: list[ExtractedProject] = []
    skills: list[ExtractedSkill] = []
    education: list[ExtractedEducation] = []
    credentials: list[ExtractedCredential] = []
    languages: list[ExtractedLanguage] = []
    interests: list[str] = []
    links: list[ExtractedLink] = []


def without_invalid(payload: dict[str, object]) -> ExtractedResume:
    """``payload`` as a reading; a bad value costs that value, or the one entry that cannot do without it."""
    while True:
        try:
            return ExtractedResume.model_validate(payload)
        except ValidationError as error:
            first = error.errors(include_input=False)[0]
            where = first["loc"][:-1] if first["type"] == "missing" else first["loc"]
            if not where:
                raise
            holder: object = payload
            for step in where[:-1]:
                holder = holder[step]  # type: ignore[index]  # the path pydantic reported exists
            del holder[where[-1]]  # type: ignore[attr-defined]  # a dict key or a list index
