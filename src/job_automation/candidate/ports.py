"""Résumé extraction DTOs, intake commands and application ports."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import datetime
from typing import Protocol

from job_automation.candidate.domain.intake import (
    DecodedDocument,
    ExtractedResume,
    IntakeReviewState,
    PendingArtifact,
)
from job_automation.candidate.domain.models import (
    Candidate,
)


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
