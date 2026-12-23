"""What the résumé intake needs from outside: a decoder, a model reading and storage."""

from __future__ import annotations

from typing import Protocol

from job_automation.candidate.domain.intake import DecodedDocument, ExtractedResume
from job_automation.candidate.domain.models import Candidate


class DocumentDecoderPort(Protocol):
    def decode(self, raw_bytes: bytes, *, filename: str, media_type: str | None = None) -> DecodedDocument: ...


class ResumeExtractionPort(Protocol):
    async def extract(self, text: str) -> ExtractedResume: ...


class CandidateRepository(Protocol):
    def get_active_candidate(self) -> Candidate | None: ...

    def save(self, candidate: Candidate, *, expected_revision: int | None) -> Candidate:
        """Raises ``StaleRevisionError`` when the stored profile is not the one ``candidate`` was made from."""
        ...
