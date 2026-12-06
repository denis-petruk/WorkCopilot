"""Résumé extraction DTOs, intake commands and application ports."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, ModelWrapValidatorHandler, model_validator

from job_automation.candidate.dates import EducationEndStatus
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
    hide_unknown_fields,
)


class _ExtractionDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    @model_validator(mode="wrap")
    @classmethod
    def _hide_unknown_fields(cls, data: object, handler: ModelWrapValidatorHandler[Self]) -> Self:
        return hide_unknown_fields(data, handler)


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


class ExtractedPositionLink(_ExtractionDTO):
    company: NonBlank
    title: NonBlank
    start_date: str | None = None


class ExtractedProject(_ExtractedEntry):
    name: NonBlank
    description: str | None = None
    position: ExtractedPositionLink | None = None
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
    interests: list[str] | None = None
    upsert_entities: tuple[UpsertEntity, ...] = ()
    delete_entity_ids: tuple[NonBlank, ...] = ()
    clear_fields: tuple[NonBlank, ...] = ()
    conflict_resolutions: tuple[ConflictResolution, ...] = ()
    ambiguity_resolutions: tuple[AmbiguityResolution, ...] = ()
    acknowledge_gap_ids: tuple[NonBlank, ...] = ()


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
        """Informational gaps do not block re-ingestion; unresolved review items do."""
        return bool(
            any(gap.blocking for gap in self.gaps)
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
    async def extract(self, text: str) -> ExtractedResume: ...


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
