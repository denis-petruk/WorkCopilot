"""What a résumé file and the model's reading of it look like."""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import ConfigDict, ValidationError

from job_automation.candidate.domain.dates import EducationEndStatus
from job_automation.candidate.domain.models import NonBlank
from job_automation.skills.domain.models import ClosedModel

# Bump when the prompt, the grounding or the mapping changes: the same file is then read again.
RESUME_EXTRACTION_VERSION = "resume-extraction-v18"


class _ExtractionDTO(ClosedModel):
    model_config = ConfigDict(strict=True)


class ExtractedSkill(_ExtractionDTO):
    name: NonBlank
    source_category: str | None = None


class ExtractedLink(_ExtractionDTO):
    type: NonBlank
    url: NonBlank


class _ExtractedEntry(_ExtractionDTO):
    start_date: str | None = None
    end_date: str | None = None
    skills: list[NonBlank] | None = None
    highlights: list[str] | None = None


class ExtractedExperience(_ExtractedEntry):
    company: NonBlank
    title: NonBlank
    location: str | None = None
    employment_type: str | None = None


class ExtractedProject(_ExtractionDTO):
    name: NonBlank
    description: str | None = None
    skills: list[NonBlank] | None = None
    highlights: list[str] | None = None
    links: list[ExtractedLink] | None = None


class ExtractedEducation(_ExtractionDTO):
    institution: NonBlank
    program: str | None = None
    credential: str | None = None
    location: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    end_date_status: EducationEndStatus | None = None
    coursework: list[str] | None = None
    skills: list[NonBlank] | None = None


class ExtractedCredential(_ExtractionDTO):
    name: NonBlank
    issuer: str | None = None
    date: str | None = None
    description: str | None = None
    skills: list[NonBlank] | None = None


class ExtractedLanguage(_ExtractionDTO):
    name: NonBlank
    proficiency: str | None = None


class ExtractedResume(_ExtractionDTO):
    first_name: str | None = None
    middle_name: str | None = None
    last_name: str | None = None
    location_country: str | None = None
    professional_summary: str | None = None
    experience: list[ExtractedExperience] | None = None
    projects: list[ExtractedProject] | None = None
    skills: list[ExtractedSkill] | None = None
    education: list[ExtractedEducation] | None = None
    credentials: list[ExtractedCredential] | None = None
    languages: list[ExtractedLanguage] | None = None
    interests: list[str] | None = None
    links: list[ExtractedLink] | None = None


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


@dataclass(frozen=True, slots=True, repr=False)
class DecodedDocument:
    text: str
    ext: str
    media_type: str
    sha256: str
    original_filename: str
