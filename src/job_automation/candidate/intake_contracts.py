"""Résumé extraction DTOs, intake commands and application ports."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, ModelWrapValidatorHandler, ValidationError, model_validator

from job_automation.candidate.models import (
    AmbiguityResolution,
    AmbiguousEntity,
    ApplicationProfile,
    Candidate,
    CandidateModel,
    ConflictResolution,
    IntakeGap,
    MergeAmbiguity,
    MergeConflict,
    NonBlank,
    PersonalInfo,
)


class _ExtractionDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    @model_validator(mode="wrap")
    @classmethod
    def _hide_unknown_fields(cls, data: object, handler: ModelWrapValidatorHandler[Self]) -> Self:
        try:
            return handler(data)
        except ValidationError as exc:
            if any(error["type"] == "extra_forbidden" for error in exc.errors(include_input=False)):
                raise ValueError("candidate:invalid_fields") from None
            raise


class ExtractedOutcome(_ExtractionDTO):
    numeric: int | float
    change_type: str
    skill: NonBlank
    evaluation_type: str | None = None
    process: NonBlank


class ExtractedAchievement(_ExtractionDTO):
    summary: NonBlank
    outcomes: list[ExtractedOutcome] | None = None


class ExtractedSkill(_ExtractionDTO):
    name: NonBlank
    category: str | None = None
    years_of_experience: float | None = None


class ExtractedLink(_ExtractionDTO):
    platform: NonBlank
    url: NonBlank
    purpose: str | None = None


class _ExtractedEntry(_ExtractionDTO):
    start: str | None = None
    end: str | None = None
    skills: list[ExtractedSkill] | None = None
    responsibilities: list[str] | None = None
    achievements: list[ExtractedAchievement] | None = None


class ExtractedExperience(_ExtractedEntry):
    company: NonBlank
    title: NonBlank
    normalized_title: str | None = None
    specializations: list[str] | None = None
    location: str | None = None
    employment_type: str | None = None


class ExtractedPositionLink(_ExtractionDTO):
    company: NonBlank
    title: NonBlank
    start: str | None = None


class ExtractedProject(_ExtractedEntry):
    name: NonBlank
    description: str | None = None
    role: str | None = None
    project_type: str | None = None
    position: ExtractedPositionLink | None = None
    links: list[ExtractedLink] | None = None


class ExtractedEducation(_ExtractionDTO):
    school: NonBlank
    level: str | None = None
    degree: str | None = None
    field_of_study: str | None = None
    start: str | None = None
    end: str | None = None


class ExtractedCredential(_ExtractionDTO):
    name: NonBlank
    date_achieved: str | None = None
    description: str | None = None


class ExtractedLanguage(_ExtractionDTO):
    name: NonBlank
    proficiency: str | None = None


class ExtractedResume(_ExtractionDTO):
    first_name: str | None = None
    middle_name: str | None = None
    last_name: str | None = None
    professional_summary: str | None = None
    experience: list[ExtractedExperience] | None = None
    projects: list[ExtractedProject] | None = None
    skills: list[ExtractedSkill] | None = None
    education: list[ExtractedEducation] | None = None
    credentials: list[ExtractedCredential] | None = None
    languages: list[ExtractedLanguage] | None = None
    interests: list[str] | None = None
    links: list[ExtractedLink] | None = None


class UpfrontPersonalFactsCommand(CandidateModel):
    personal_info: PersonalInfo
    application_profile: ApplicationProfile = Field(default_factory=ApplicationProfile)
    expected_revision: int | None = Field(default=None, ge=0)


class UpsertEntity(CandidateModel):
    entity: AmbiguousEntity
    parent_entity_id: NonBlank | None = None


class ReviewPatchCommand(CandidateModel):
    candidate_id: NonBlank
    expected_revision: int = Field(ge=0)
    personal_info: PersonalInfo | None = None
    application_profile: ApplicationProfile | None = None
    professional_summary: str | None = None
    upsert_entities: tuple[UpsertEntity, ...] = ()
    delete_entity_ids: tuple[NonBlank, ...] = ()
    clear_fields: tuple[NonBlank, ...] = ()
    conflict_resolutions: tuple[ConflictResolution, ...] = ()
    ambiguity_resolutions: tuple[AmbiguityResolution, ...] = ()


class ConfirmReadyCommand(CandidateModel):
    candidate_id: NonBlank
    expected_revision: int = Field(ge=0)


@dataclass(frozen=True, slots=True, repr=False)
class DecodedDocument:
    text: str
    ext: str
    media_type: str
    sha256: str
    original_filename: str


@dataclass(frozen=True, slots=True, repr=False)
class PendingArtifact:
    artifact_id: str
    rel_path: str
    media_type: str
    original_filename: str
    sha256: str
    byte_size: int
    created_at: datetime


class IntakeReviewState(CandidateModel):
    base_revision: int = Field(ge=0)
    upfront_facts_reviewed: bool = False
    gaps: tuple[IntakeGap, ...] = ()
    ambiguities: tuple[MergeAmbiguity, ...] = ()
    conflicts: tuple[MergeConflict, ...] = ()

    @property
    def has_pending_items(self) -> bool:
        return bool(
            self.gaps
            or any(item.resolution_status == "pending" for item in self.ambiguities)
            or any(item.resolution_status == "pending" for item in self.conflicts)
        )


@dataclass(frozen=True, slots=True, repr=False)
class MergeResult:
    candidate: Candidate
    review: IntakeReviewState
    has_semantic_delta: bool


class DocumentDecoderPort(Protocol):
    def decode(self, raw_bytes: bytes, *, filename: str, media_type: str | None = None) -> DecodedDocument: ...


class ArtifactStorePort(Protocol):
    def import_lock(self) -> AbstractContextManager[bool]: ...

    def write_reserved_artifact(self, artifact: PendingArtifact, raw_bytes: bytes) -> None: ...

    def delete_staged_or_orphan(self, artifact_id: str, rel_path: str) -> None: ...

    def cleanup_orphan_files(self, *, is_referenced: Callable[[str, str], bool], now: datetime) -> int: ...


class ResumeExtractionPort(Protocol):
    async def extract(
        self, text: str, *, reference_year: int | None = None
    ) -> ExtractedResume: ...


class CandidateRepository(Protocol):
    def get_active_candidate(self) -> tuple[Candidate, IntakeReviewState | None] | None: ...

    def get_artifact_sha256(self, artifact_id: str) -> str | None: ...

    def reserve_pending_artifact(self, artifact: PendingArtifact) -> None: ...

    def delete_pending_artifact(self, artifact_id: str) -> None: ...

    def upsert_upfront_candidate(
        self, candidate: Candidate, review: IntakeReviewState, *, expected_revision: int | None
    ) -> Candidate: ...

    def commit_intake_result(
        self,
        *,
        candidate: Candidate,
        review: IntakeReviewState,
        promote_artifact_id: str | None,
        expected_revision: int | None,
        now: datetime,
    ) -> Candidate: ...

    def save_review_update(
        self, *, candidate: Candidate, review: IntakeReviewState, expected_revision: int
    ) -> Candidate: ...

    def reconcile_orphan_artifacts(self, store: ArtifactStorePort, *, now: datetime) -> int: ...
