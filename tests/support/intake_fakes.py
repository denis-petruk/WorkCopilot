"""In-memory ports for one résumé import through CandidateIntakeService: no model, no disk."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime

from job_automation.candidate.application.service import CandidateIntakeService
from job_automation.candidate.domain.intake import DecodedDocument, ExtractedResume, IntakeReviewState, PendingArtifact
from job_automation.candidate.domain.models import Candidate
from job_automation.candidate.ports import (
    ArtifactStorePort,
    CandidateRepository,
    DocumentDecoderPort,
    ResumeExtractionPort,
)


class _Decoder(DocumentDecoderPort):
    def __init__(self, text: str) -> None:
        self._text = text

    def decode(self, raw_bytes: bytes, *, filename: str, media_type: str | None = None) -> DecodedDocument:
        return DecodedDocument(self._text, "txt", "text/plain", f"sha-{len(raw_bytes)}", filename)


class _Artifacts(ArtifactStorePort):
    @contextmanager
    def import_lock(self) -> Iterator[bool]:
        yield True

    def write_reserved_artifact(self, artifact: PendingArtifact, raw_bytes: bytes) -> None:
        return None

    def delete_staged_or_orphan(self, artifact_id: str, rel_path: str) -> None:
        return None

    def cleanup_orphan_files(self, *, is_referenced: Callable[[str, str], bool], now: datetime) -> int:
        return 0


class _Extractor(ResumeExtractionPort):
    def __init__(self, payload: ExtractedResume) -> None:
        self._payload = payload

    async def extract(self, text: str) -> ExtractedResume:
        return self._payload


class MemoryRepo(CandidateRepository):
    def __init__(self, initial: Candidate | None = None, review: IntakeReviewState | None = None) -> None:
        self.candidate = initial
        self.review = review
        self.shas: dict[str, str] = {}

    def get_active_candidate(self) -> tuple[Candidate, IntakeReviewState | None] | None:
        return None if self.candidate is None else (self.candidate, self.review)

    def get_artifact_sha256(self, artifact_id: str) -> str | None:
        return self.shas.get(artifact_id)

    def reserve_pending_artifact(self, artifact: PendingArtifact) -> None:
        self.shas[artifact.artifact_id] = artifact.sha256

    def delete_pending_artifact(self, artifact_id: str) -> None:
        self.shas.pop(artifact_id, None)

    def upsert_upfront_candidate(
        self, candidate: Candidate, review: IntakeReviewState, *, expected_revision: int | None
    ) -> Candidate:
        raise AssertionError("not used")

    def commit_intake_result(
        self,
        *,
        candidate: Candidate,
        review: IntakeReviewState,
        promote_artifact_id: str | None,
        expected_revision: int | None,
        now: datetime,
    ) -> Candidate:
        revision = (expected_revision or 0) + 1
        self.candidate = candidate.model_copy(update={"revision": revision, "intake_status": "in_review"})
        self.review = review
        return self.candidate

    def save_review_update(
        self, *, candidate: Candidate, review: IntakeReviewState, expected_revision: int
    ) -> Candidate:
        raise AssertionError("not used")

    def reconcile_orphan_artifacts(self, store: ArtifactStorePort, *, now: datetime) -> int:
        return 0


def load_resume(
    repo: MemoryRepo,
    text: str,
    payload: ExtractedResume,
    *,
    now: datetime,
    revision: int | None,
    owner_name: str | None = None,
) -> Candidate:
    """One import with nothing marked private; returns the saved profile."""
    service = CandidateIntakeService(
        decoder=_Decoder(text), artifact_store=_Artifacts(), extractor=_Extractor(payload), repository=repo,
        clock=lambda: now,
    )  # fmt: skip
    job = service.ingest_and_extract_resume(
        private_lines=(), raw_bytes=text.encode(), filename="cv.txt", expected_revision=revision,
        owner_name=owner_name,
    )  # fmt: skip
    return asyncio.run(job)[0]
