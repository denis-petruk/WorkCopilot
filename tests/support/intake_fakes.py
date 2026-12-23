"""In-memory ports for one résumé import through CandidateIntakeService: no model, no disk."""

from __future__ import annotations

import asyncio
from datetime import datetime

from job_automation.candidate.application.service import CandidateIntakeService
from job_automation.candidate.domain.intake import DecodedDocument, ExtractedResume
from job_automation.candidate.domain.models import Candidate
from job_automation.candidate.ports import CandidateRepository, DocumentDecoderPort, ResumeExtractionPort


class _Decoder(DocumentDecoderPort):
    def __init__(self, text: str) -> None:
        self._text = text

    def decode(self, raw_bytes: bytes, *, filename: str, media_type: str | None = None) -> DecodedDocument:
        return DecodedDocument(self._text, "txt", "text/plain", f"sha-{len(raw_bytes)}", filename)


class _Extractor(ResumeExtractionPort):
    def __init__(self, payload: ExtractedResume) -> None:
        self._payload = payload

    async def extract(self, text: str) -> ExtractedResume:
        return self._payload


class MemoryRepo(CandidateRepository):
    def __init__(self, initial: Candidate | None = None) -> None:
        self.candidate = initial

    def get_active_candidate(self) -> Candidate | None:
        return self.candidate

    def save(self, candidate: Candidate, *, expected_revision: int | None) -> Candidate:
        self.candidate = candidate.model_copy(update={"revision": (expected_revision or 0) + 1})
        return self.candidate


def load_resume(
    repo: MemoryRepo, text: str, payload: ExtractedResume, *, now: datetime, owner_name: str | None = None
) -> Candidate:
    """One import with nothing marked private; returns the saved profile."""
    service = CandidateIntakeService(
        decoder=_Decoder(text), extractor=_Extractor(payload), repository=repo, clock=lambda: now
    )
    return asyncio.run(service.ingest_and_extract_resume(
        private_lines=(), raw_bytes=text.encode(), filename="cv.txt", owner_name=owner_name
    ))  # fmt: skip
