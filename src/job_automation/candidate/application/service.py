"""Application use cases for local résumé import and Candidate review."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime
from typing import NamedTuple
from uuid import uuid4

from job_automation.candidate.domain.extraction import (
    bind_extraction_notices,
    clean_candidate_skills,
    map_extracted_resume_indexed,
    project_tech_stacks,
    remap_review_skill_ids,
    section_skills,
    skill_id_map,
    validate_and_normalize_extraction,
)
from job_automation.candidate.domain.identity import (
    WithheldIdentity,
    name_fields,
    owner_words,
    restore_links,
    withhold_identity,
)
from job_automation.candidate.domain.intake import (
    ROLE_EVIDENCE_REVIEW,
    ConfirmReadyCommand,
    DecodedDocument,
    ExtractedResume,
    IntakeReviewState,
    MergeResult,
    PendingArtifact,
    ReviewPatchCommand,
    UpfrontPersonalFactsCommand,
)
from job_automation.candidate.domain.merge import (
    apply_human_review_patch,
    build_review_readiness_snapshot,
    merge_candidate,
)
from job_automation.candidate.domain.models import (
    SEND_REVIEW_VERSION,
    Candidate,
    IntakeGap,
    PersonalInfo,
    entity_id,
    intake_gap,
)
from job_automation.candidate.domain.privacy import extract_and_scrub_local_pii
from job_automation.candidate.domain.skill_names import PlainSkillNames, SkillNames, match_text
from job_automation.candidate.domain.work_auth import with_home_work_authorization
from job_automation.candidate.ports import (
    ArtifactStorePort,
    CandidateRepository,
    DocumentDecoderPort,
    ResumeExtractionPort,
)
from job_automation.shared.egress import known_identifiers
from job_automation.shared.errors import (
    CandidateNotFoundError,
    CandidateNotReadyError,
    PersistenceError,
    SendReviewRequiredError,
    StaleRevisionError,
)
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
    local = extract_and_scrub_local_pii(text)
    words = owner_words(text, local, owner_name=owner_name, stored=_confirmed_name(candidate))
    if owner_name and candidate is not None:  # the owner's correction wins over the stored name
        info = candidate.personal_info.model_copy(update=dict(name_fields(words)))
        candidate = candidate.model_copy(update={"personal_info": info})
    # Decided by code, then checked by the owner, before anything is stored or sent.
    released = tuple(released_lines)
    marks = tuple(private_lines or ())
    held = withhold_identity(text, local, words, private_lines=marks, released_lines=released)
    known = candidate.private_line_hashes if candidate is not None else frozenset()
    freed = {line.strip() for line in released}
    remembered = tuple(
        line for line in held.text.splitlines() if _line_hash(line) in known and line.strip() not in freed
    )
    if remembered:  # marked at an earlier load: kept back again unless released now
        marks = (*marks, *remembered)
        held = withhold_identity(text, local, words, private_lines=marks, released_lines=released)
    return _HeldBack(candidate, words, held, marks, known, freed)


def _send_review(candidate: Candidate | None, held: WithheldIdentity, *, stale: bool) -> SendReviewRequiredError:
    """What the owner has to check before the first model call."""
    shown = tuple(line for line in held.text.splitlines() if line.strip())
    links = tuple(f"{token} = {url}" for token, url in held.urls if token in held.text)
    replaced: tuple[str, ...] = ()
    if candidate is not None:
        replaced = candidate.resume_entries()
        if not stale:  # only the entries this text no longer supports
            staying = set(candidate.supported_by(held.approved, held.withheld).resume_entries())
            replaced = tuple(entry for entry in replaced if entry not in staying)
    return SendReviewRequiredError(shown, held.withheld, links, replaced)


def _carried_over(
    candidate: Candidate | None, review: IntakeReviewState | None, held: WithheldIdentity, *, stale: bool
) -> tuple[Candidate | None, IntakeReviewState | None]:
    """The stored rows the newly approved text still supports. From here on, nothing reads the whole résumé."""
    if candidate is None:
        return None, review
    if stale:  # it may hold lines the owner has just kept back
        candidate, review = candidate.without_resume_content(), None
    pruned = candidate.supported_by("\n".join((held.approved, *held.links)), held.withheld)
    return (pruned, None) if pruned != candidate else (candidate, review)


def _merge_extracted(
    candidate: Candidate | None,
    review: IntakeReviewState | None,
    extracted: ExtractedResume,
    names: SkillNames,
    back: _HeldBack,
) -> MergeResult:
    approved = back.held.approved
    linked = "\n".join((approved, *back.held.links))  # the header links code itself read and added back
    normalized = validate_and_normalize_extraction(extracted, source_text=linked, names=names)
    incoming, position_ids, local_gaps = map_extracted_resume_indexed(
        normalized.payload, back.held.local, candidate_id=candidate.candidate_id if candidate else None,
        names=names, tech_stacks=project_tech_stacks(approved),
        source_text=approved,
    )
    named = incoming.personal_info.model_copy(update=dict(name_fields(back.words)))  # never from the model
    incoming = incoming.model_copy(update={"personal_info": named})
    recovery_gaps: tuple[IntakeGap, ...] = ()
    if extracted.role_evidence_only:
        recovery_gaps = (intake_gap("employment", ROLE_EVIDENCE_REVIEW, blocking=True),)
    # A later model response cannot prove omitted roles were recovered.
    # Preserve the prior gap until the user explicitly reviews and acknowledges it.
    return merge_candidate(
        candidate,
        incoming,
        sensitivity_flags=back.held.local.sensitivity_flags,
        existing_review=review,
        extraction_gaps=(
            *bind_extraction_notices(incoming, normalized.notices, position_ids=position_ids),
            *local_gaps,
            *recovery_gaps,
        ),
    )


def _finalize(
    merged: MergeResult, names: SkillNames, back: _HeldBack, now: datetime, *, owner_named: bool
) -> tuple[Candidate, IntakeReviewState]:
    """Clean the skills, add the work authorization suggestion and record what the owner approved."""
    approved = back.held.approved
    section = {match_text(n): (n, c) for n, c in section_skills(approved, names)}
    cleaned = clean_candidate_skills(
        merged.candidate.skills, names=names, confirmed=merged.candidate.confirmed_fields,
        section=section, source_text=approved,
    )
    final = with_home_work_authorization(merged.candidate.model_copy(update={"skills": cleaned}), now)
    marked = {_line_hash(line) for line in back.marks if line.strip()}
    final = final.model_copy(update={
        "private_line_hashes": (back.known - {_line_hash(line) for line in back.freed}) | marked,
        "send_review_version": SEND_REVIEW_VERSION,
        "reviewed_resume_sha256": hashlib.sha256(approved.encode("utf-8")).hexdigest(),
    })  # fmt: skip
    if owner_named:  # typed by the owner, so it is confirmed
        typed = {f"personal_info.{key}" for key, value in name_fields(back.words).items() if value}
        final = final.model_copy(update={"confirmed_fields": final.confirmed_fields | typed})
    review = remap_review_skill_ids(merged.review, skill_id_map(merged.candidate.skills, cleaned, names=names))
    return final, review


def _with_birth_date(candidate: Candidate, date_of_birth: date | None) -> Candidate:
    field = "personal_info.date_of_birth"
    cleared = candidate.cleared_fields
    return candidate.model_copy(update={
        "personal_info": candidate.personal_info.model_copy(update={"date_of_birth": date_of_birth}),
        "confirmed_fields": candidate.confirmed_fields | {field},
        "cleared_fields": cleared | {field} if date_of_birth is None else cleared - {field},
    })  # fmt: skip


class CandidateIntakeService:
    def __init__(
        self,
        *,
        decoder: DocumentDecoderPort,
        artifact_store: ArtifactStorePort,
        extractor: ResumeExtractionPort,
        repository: CandidateRepository,
        max_extract_chars: int = 20_000,
        clock: Callable[[], datetime] = utc_now,
        skill_names: Callable[[], SkillNames] = PlainSkillNames,
    ) -> None:
        self._decoder = decoder
        self._artifacts = artifact_store
        self._extractor = extractor
        self._repository = repository
        self._max_extract_chars = max_extract_chars
        self._clock = clock
        self._skill_names = skill_names

    def get_active_state(self) -> tuple[Candidate, IntakeReviewState | None] | None:
        return self._repository.get_active_candidate()

    def _at_revision(
        self, expected_revision: int | None, *, candidate_id: str | None = None,
    ) -> tuple[Candidate, IntakeReviewState | None] | None:
        state = self.get_active_state()
        candidate = state[0] if state is not None else None
        if candidate_id is not None and (candidate is None or candidate.candidate_id != candidate_id):
            raise CandidateNotFoundError("candidate:not_found")
        actual = candidate.revision if candidate is not None else None
        if actual != expected_revision:
            raise StaleRevisionError("candidate:stale_revision")
        return state

    def submit_upfront_facts(self, cmd: UpfrontPersonalFactsCommand) -> Candidate:
        now = self._clock()
        state = self._at_revision(cmd.expected_revision)
        candidate, review = state if state is not None else (Candidate(candidate_id=f"cand-{uuid4().hex}"), None)
        if "date_of_birth" in cmd.personal_info.model_fields_set:
            cmd.personal_info.compute_age(now.date())
            candidate = _with_birth_date(candidate, cmd.personal_info.date_of_birth)
        upfront_review = (review or IntakeReviewState(base_revision=candidate.revision)).model_copy(
            update={"upfront_facts_reviewed": True},
        )
        candidate, updated_review = apply_human_review_patch(
            candidate,
            upfront_review,
            ReviewPatchCommand(
                candidate_id=candidate.candidate_id,
                expected_revision=candidate.revision,
                personal_info=PersonalInfo.model_validate(
                    cmd.personal_info.model_dump(exclude_unset=True, exclude={"date_of_birth"}),
                ),
                application_profile=cmd.application_profile if "application_profile" in cmd.model_fields_set else None,
            ),
            now=now,
        )
        return self._repository.upsert_upfront_candidate(
            candidate, updated_review, expected_revision=cmd.expected_revision,
        )

    async def ingest_and_extract_resume(
        self,
        *,
        raw_bytes: bytes,
        filename: str,
        media_type: str | None = None,
        expected_revision: int | None = None,
        owner_name: str | None = None,
        private_lines: Sequence[str] | None = None,
        released_lines: Sequence[str] = (),
    ) -> tuple[Candidate, IntakeReviewState]:
        """Before any model call, raises ``OwnerNameRequiredError`` when the name cannot be read with confidence
        and ``SendReviewRequiredError`` until ``private_lines`` says the owner has checked what will be sent
        (empty when nothing more is personal). ``released_lines`` are withheld lines the owner lets go."""
        document = self._decoder.decode(raw_bytes, filename=filename, media_type=media_type)
        with self._artifacts.import_lock() as acquired:
            if not acquired:
                raise PersistenceError("artifact:import_in_progress")
            candidate, review = self._at_revision(expected_revision) or (None, None)
            held_artifact = candidate.master_artifact_id if candidate is not None else None
            same_document = (
                held_artifact is not None and self._repository.get_artifact_sha256(held_artifact) == document.sha256
            )
            stale = candidate is not None and candidate.needs_resume_review
            if same_document and not owner_name and not stale:
                if candidate is not None and review is not None and not review.has_pending_items:
                    return candidate, review  # nothing to read again
            if len(document.text) > self._max_extract_chars:
                raise LLMContextOverflow("resume:character_limit")
            back = _hold_back(
                document.text, candidate, owner_name=owner_name, private_lines=private_lines,
                released_lines=released_lines,
            )
            if private_lines is None:
                raise _send_review(back.candidate, back.held, stale=stale)

            candidate, review = _carried_over(back.candidate, review, back.held, stale=stale)
            now = self._clock()
            pending = None if same_document else self._reserve(document, len(raw_bytes), now)
            try:
                if pending is not None:
                    self._artifacts.write_reserved_artifact(pending, raw_bytes)
                merged, names = await self._extract_and_merge(candidate, review, back)
                final, review = _finalize(merged, names, back, now, owner_named=bool(owner_name))
                saved = self._repository.commit_intake_result(
                    candidate=final,
                    review=review,
                    promote_artifact_id=pending.artifact_id if pending else None,
                    expected_revision=expected_revision,
                    now=self._clock(),
                )
            except BaseException as error:
                if pending is not None:
                    self._discard(pending, error)
                raise

            return saved, review.model_copy(update={"base_revision": saved.revision})

    async def _extract_and_merge(
        self, candidate: Candidate | None, review: IntakeReviewState | None, back: _HeldBack
    ) -> tuple[MergeResult, SkillNames]:
        """The one model call: only the held-back text is sent."""
        with known_identifiers(back.held.identifiers):
            extracted = restore_links(await self._extractor.extract(back.held.text), back.held)
        names = self._skill_names()
        return _merge_extracted(candidate, review, extracted, names, back), names

    def _reserve(self, document: DecodedDocument, byte_size: int, now: datetime) -> PendingArtifact:
        artifact_id = f"art-{uuid4().hex}"
        pending = PendingArtifact(
            artifact_id=artifact_id,
            rel_path=f"artifacts/master/{artifact_id}.{document.ext}",
            media_type=document.media_type,
            original_filename=document.original_filename,
            sha256=document.sha256,
            byte_size=byte_size,
            created_at=now,
        )
        self._repository.reserve_pending_artifact(pending)
        return pending

    def _discard(self, pending: PendingArtifact, error: BaseException) -> None:
        """Remove the artifact of a failed import."""
        try:
            # Leave the reservation for reconciliation if the file could not be removed.
            # A successful promotion is authoritative even if the adapter subsequently reports failure.
            if self._repository.get_artifact_sha256(pending.artifact_id) is None:
                self._artifacts.delete_staged_or_orphan(pending.artifact_id, pending.rel_path)
                self._repository.delete_pending_artifact(pending.artifact_id)
        except (OSError, PersistenceError):
            error.add_note("artifact:pending_cleanup_deferred")

    def _reviewed_state(
        self, expected_revision: int, candidate_id: str
    ) -> tuple[Candidate, IntakeReviewState]:
        state = self._at_revision(expected_revision, candidate_id=candidate_id)
        if state is None:
            raise CandidateNotFoundError("candidate:not_found")
        candidate, review = state
        if review is None:
            raise CandidateNotReadyError("candidate:review_missing")
        return candidate, review

    def apply_review_edits(self, cmd: ReviewPatchCommand) -> tuple[Candidate, IntakeReviewState]:
        candidate, review = self._reviewed_state(cmd.expected_revision, cmd.candidate_id)
        updated, edited = apply_human_review_patch(candidate, review, cmd, now=self._clock())
        before = {entity_id(row) for _, _, row in candidate.entities()}
        added = {entity_id(row) for _, _, row in updated.entities()} - before
        updated = updated.model_copy(update={"typed_ids": updated.typed_ids | added})
        saved = self._repository.save_review_update(
            candidate=updated, review=edited, expected_revision=cmd.expected_revision,
        )
        return saved, edited.model_copy(update={"base_revision": saved.revision})

    def confirm_candidate_ready(self, cmd: ConfirmReadyCommand) -> Candidate:
        candidate, review = self._reviewed_state(cmd.expected_revision, cmd.candidate_id)
        confirmed = candidate.confirm_ready(
            self._clock(), review_state=build_review_readiness_snapshot(candidate, review),
        )
        return self._repository.save_review_update(
            candidate=confirmed, review=review, expected_revision=cmd.expected_revision,
        )

    def reconcile_orphan_artifacts(self) -> int:
        return self._repository.reconcile_orphan_artifacts(self._artifacts, now=self._clock())
