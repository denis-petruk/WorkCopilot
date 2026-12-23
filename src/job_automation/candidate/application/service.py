"""Application use cases for local résumé import and Candidate review."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence
from datetime import UTC, datetime

from job_automation.candidate.domain.extraction import checked_extraction, map_extracted_resume
from job_automation.candidate.domain.identity import (
    WithheldIdentity,
    name_fields,
    owner_words,
    restore_links,
    withhold_identity,
)
from job_automation.candidate.domain.intake import RESUME_EXTRACTION_VERSION
from job_automation.candidate.domain.models import SEND_REVIEW_VERSION, ApplicationProfile, Candidate, PersonalInfo
from job_automation.candidate.domain.review import confirm_details, replace_resume
from job_automation.candidate.ports import CandidateRepository, DocumentDecoderPort, ResumeExtractionPort
from job_automation.shared.egress import known_identifiers
from job_automation.shared.errors import CandidateNotReadyError, SendReviewRequiredError
from job_automation.shared.llm import LLMContextOverflow

_MAX_CHARS = 20_000  # of résumé text


def utc_now() -> datetime:
    return datetime.now(UTC)


def _line_hash(line: str) -> str:
    return hashlib.sha256(line.strip().encode("utf-8")).hexdigest()


def _hold_back(
    text: str, words: tuple[str, ...], known: frozenset[str], private: Sequence[str], released: Sequence[str]
) -> tuple[WithheldIdentity, frozenset[str]]:
    """What may be sent, and the hashes of every line the owner has marked private, now or at an earlier load."""
    freed = {line.strip() for line in released}
    marks = [line for line in private if line.strip()]
    held = withhold_identity(text, words, private_lines=tuple(marks), released_lines=tuple(released))
    remembered = [
        line for line in held.text.splitlines() if _line_hash(line) in known and line.strip() not in freed
    ]
    if remembered:  # marked at an earlier load: kept back again unless released now
        marks += remembered
        held = withhold_identity(text, words, private_lines=tuple(marks), released_lines=tuple(released))
    return held, (known - set(map(_line_hash, freed))) | set(map(_line_hash, marks))


class CandidateIntakeService:
    def __init__(
        self,
        *,
        decoder: DocumentDecoderPort,
        extractor: ResumeExtractionPort,
        repository: CandidateRepository,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._decoder = decoder
        self._extractor = extractor
        self._repository = repository
        self._clock = clock

    def active_candidate(self) -> Candidate | None:
        return self._repository.get_active_candidate()

    async def ingest_and_extract_resume(
        self,
        *,
        raw_bytes: bytes,
        filename: str,
        owner_name: str | None = None,
        private_lines: Sequence[str] | None = None,
        released_lines: Sequence[str] = (),
    ) -> Candidate:
        """Before any model call, raises ``OwnerNameRequiredError`` when the name cannot be read with confidence
        and ``SendReviewRequiredError`` until ``private_lines`` says the owner has checked what will be sent
        (empty when nothing more is personal). ``released_lines`` are withheld lines the owner lets go.
        The file itself is never stored."""
        text = self._decoder.decode(raw_bytes, filename=filename)
        if len(text) > _MAX_CHARS:
            raise LLMContextOverflow("resume:character_limit")
        stored = self.active_candidate()
        words = owner_words(text, owner_name=owner_name)
        named = dict(name_fields(words))  # never from the model
        known = stored.private_line_hashes if stored else frozenset()
        held, marked = _hold_back(text, words, known, private_lines or (), released_lines)
        if private_lines is None:
            shown = tuple(line for line in held.text.splitlines() if line.strip())
            raise SendReviewRequiredError(shown, held.withheld, held.releasable)
        reading = {
            "reviewed_resume_sha256": hashlib.sha256(held.approved.encode("utf-8")).hexdigest(),
            "extraction_version": RESUME_EXTRACTION_VERSION, "private_line_hashes": marked,
            "send_review_version": SEND_REVIEW_VERSION,
        }  # fmt: skip
        if stored and all(getattr(stored, key) == value for key, value in reading.items()) and all(
            getattr(stored.personal_info, key) == value for key, value in named.items()
        ):
            return stored  # the same lines read again would change nothing
        with known_identifiers(held.identifiers):  # only the held-back text is sent
            extracted = restore_links(await self._extractor.extract(held.text), held)
        linked = "\n".join((held.approved, *held.links))  # the header links code itself read and added back
        read = map_extracted_resume(checked_extraction(extracted, source_text=linked), held.local)
        profile = replace_resume(stored, read)
        info = profile.personal_info.model_copy(update=named)
        return self._repository.save(
            profile.model_copy(update={"personal_info": info, **reading}),
            expected_revision=stored.revision if stored else None,
        )

    def confirm(self, info: PersonalInfo, profile: ApplicationProfile) -> Candidate:
        """Store what the owner typed and answered; from then on the profile may be used."""
        stored = self.active_candidate()
        if stored is None:
            raise CandidateNotReadyError("candidate:not_found")
        return self._repository.save(
            confirm_details(stored, info, profile, self._clock()), expected_revision=stored.revision
        )
