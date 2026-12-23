"""Application use cases for local résumé import and Candidate review."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import NamedTuple

from job_automation.candidate.domain.extraction import checked_extraction, map_extracted_resume
from job_automation.candidate.domain.identity import (
    WithheldIdentity,
    name_fields,
    owner_words,
    restore_links,
    withhold_identity,
)
from job_automation.candidate.domain.intake import RESUME_EXTRACTION_VERSION, ExtractedResume
from job_automation.candidate.domain.models import SEND_REVIEW_VERSION, ApplicationProfile, Candidate, PersonalInfo
from job_automation.candidate.domain.review import confirm_details, replace_resume
from job_automation.candidate.domain.skill_names import PlainSkillNames, SkillNames
from job_automation.candidate.domain.work_auth import with_home_work_authorization
from job_automation.candidate.ports import CandidateRepository, DocumentDecoderPort, ResumeExtractionPort
from job_automation.shared.egress import known_identifiers
from job_automation.shared.errors import CandidateNotReadyError, SendReviewRequiredError
from job_automation.shared.llm import LLMContextOverflow


def utc_now() -> datetime:
    return datetime.now(UTC)


def _confirmed_name(candidate: Candidate | None) -> tuple[str, ...]:
    """The stored name, when the user has confirmed it."""
    if candidate is None or "personal_info.first_name" not in candidate.confirmed_fields:
        return ()
    info = candidate.personal_info
    return tuple(n for value in (info.first_name, info.middle_name, info.last_name) if value for n in value.split())


def _line_hash(line: str) -> str:
    return hashlib.sha256(line.strip().encode("utf-8")).hexdigest()


class _HeldBack(NamedTuple):
    """What code decided to send and keep, before anything is stored or sent."""

    candidate: Candidate | None  # with the owner's correction of the name
    words: tuple[str, ...]  # the owner's name
    held: WithheldIdentity
    marks: tuple[str, ...]  # lines the owner marked private, now and at earlier loads
    known: frozenset[str]  # hashes of the lines marked at earlier loads
    freed: set[str]  # lines the owner released now


def _hold_back(
    text: str,
    candidate: Candidate | None,
    *,
    owner_name: str | None,
    private_lines: Sequence[str] | None,
    released_lines: Sequence[str],
) -> _HeldBack:
    words = owner_words(text, owner_name=owner_name, stored=_confirmed_name(candidate))
    if owner_name and candidate is not None:  # the owner's correction wins over the stored name
        info = candidate.personal_info.model_copy(update=dict(name_fields(words)))
        candidate = candidate.model_copy(update={"personal_info": info})
    # Decided by code, then checked by the owner, before anything is stored or sent.
    released = tuple(released_lines)
    marks = tuple(private_lines or ())
    held = withhold_identity(text, words, private_lines=marks, released_lines=released)
    known = candidate.private_line_hashes if candidate is not None else frozenset()
    freed = {line.strip() for line in released}
    remembered = tuple(
        line for line in held.text.splitlines() if _line_hash(line) in known and line.strip() not in freed
    )
    if remembered:  # marked at an earlier load: kept back again unless released now
        marks = (*marks, *remembered)
        held = withhold_identity(text, words, private_lines=marks, released_lines=released)
    return _HeldBack(candidate, words, held, marks, known, freed)


def _same_reading(back: _HeldBack) -> bool:
    """The stored profile was read, by this version, from exactly the text the owner approved now."""
    stored, approved = back.candidate, hashlib.sha256(back.held.approved.encode("utf-8")).hexdigest()
    return stored is not None and not stored.needs_resume_review and (
        (stored.reviewed_resume_sha256, stored.extraction_version) == (approved, RESUME_EXTRACTION_VERSION)
    )


def _send_review(candidate: Candidate | None, held: WithheldIdentity) -> SendReviewRequiredError:
    shown = tuple(line for line in held.text.splitlines() if line.strip())
    links = tuple(f"{token} = {url}" for token, url in held.urls if token in held.text)
    replaced = candidate.resume_entries() if candidate is not None else ()
    return SendReviewRequiredError(shown, held.withheld, links, replaced, held.releasable)


def _read_profile(extracted: ExtractedResume, names: SkillNames, back: _HeldBack) -> Candidate:
    """The profile the newly read résumé gives."""
    stored, approved = back.candidate, back.held.approved
    linked = "\n".join((approved, *back.held.links))  # the header links code itself read and added back
    checked = checked_extraction(extracted, source_text=linked, names=names)
    read = map_extracted_resume(
        checked, back.held.local, candidate_id=stored.candidate_id if stored else None, names=names
    )
    read = read.model_copy(update={
        "personal_info": read.personal_info.model_copy(update=dict(name_fields(back.words))),  # never from the model
        "extraction_version": RESUME_EXTRACTION_VERSION,
    })  # fmt: skip
    return replace_resume(stored, read)


def _finalize(profile: Candidate, back: _HeldBack, now: datetime, *, owner_named: bool) -> Candidate:
    """Add the work authorization suggestion and record what the owner approved."""
    final = with_home_work_authorization(profile, now)
    marked = {_line_hash(line) for line in back.marks if line.strip()}
    final = final.model_copy(update={
        "private_line_hashes": (back.known - {_line_hash(line) for line in back.freed}) | marked,
        "send_review_version": SEND_REVIEW_VERSION,
        "reviewed_resume_sha256": hashlib.sha256(back.held.approved.encode("utf-8")).hexdigest(),
    })  # fmt: skip
    if owner_named:  # typed by the owner, so it is confirmed
        typed = {f"personal_info.{key}" for key, value in name_fields(back.words).items() if value}
        final = final.model_copy(update={"confirmed_fields": final.confirmed_fields | typed})
    return final


class CandidateIntakeService:
    def __init__(
        self,
        *,
        decoder: DocumentDecoderPort,
        extractor: ResumeExtractionPort,
        repository: CandidateRepository,
        max_extract_chars: int = 20_000,
        clock: Callable[[], datetime] = utc_now,
        skill_names: Callable[[], SkillNames] = PlainSkillNames,
    ) -> None:
        self._decoder = decoder
        self._extractor = extractor
        self._repository = repository
        self._max_extract_chars = max_extract_chars
        self._clock = clock
        self._skill_names = skill_names

    def active_candidate(self) -> Candidate | None:
        return self._repository.get_active_candidate()

    async def ingest_and_extract_resume(
        self,
        *,
        raw_bytes: bytes,
        filename: str,
        media_type: str | None = None,
        owner_name: str | None = None,
        private_lines: Sequence[str] | None = None,
        released_lines: Sequence[str] = (),
    ) -> Candidate:
        """Before any model call, raises ``OwnerNameRequiredError`` when the name cannot be read with confidence
        and ``SendReviewRequiredError`` until ``private_lines`` says the owner has checked what will be sent
        (empty when nothing more is personal). ``released_lines`` are withheld lines the owner lets go.
        The file itself is never stored."""
        text = self._decoder.decode(raw_bytes, filename=filename, media_type=media_type).text
        if len(text) > self._max_extract_chars:
            raise LLMContextOverflow("resume:character_limit")
        stored = self.active_candidate()
        back = _hold_back(
            text, stored, owner_name=owner_name, private_lines=private_lines, released_lines=released_lines
        )
        if private_lines is None:
            raise _send_review(back.candidate, back.held)
        if stored is not None and back.candidate == stored and _same_reading(back):
            return stored  # the same lines read again would change nothing
        with known_identifiers(back.held.identifiers):  # only the held-back text is sent
            extracted = restore_links(await self._extractor.extract(back.held.text), back.held)
        profile = _read_profile(extracted, self._skill_names(), back)
        final = _finalize(profile, back, self._clock(), owner_named=bool(owner_name))
        return self._repository.save(final, expected_revision=stored.revision if stored else None)

    def confirm(self, info: PersonalInfo, profile: ApplicationProfile) -> Candidate:
        """Store what the owner typed and answered; from then on the profile may be used."""
        stored = self.active_candidate()
        if stored is None:
            raise CandidateNotReadyError("candidate:not_found")
        return self._repository.save(
            confirm_details(stored, info, profile, self._clock()), expected_revision=stored.revision
        )
