"""What a load keeps, what still needs a check, and the owner's edits."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from pydantic import BaseModel

from job_automation.candidate.domain.intake import ROLE_EVIDENCE_REVIEW, IntakeReviewState, ReviewPatchCommand
from job_automation.candidate.domain.models import (
    ENTITY_COLLECTIONS,
    ApplicationProfile,
    Candidate,
    Education,
    IntakeGap,
    Location,
    PersonalInfo,
    Position,
    ReviewReadinessSnapshot,
    entity_id,
    intake_gap,
)
from job_automation.shared.errors import CandidateInvariantError, StaleRevisionError

_PRESERVED_GAP_REASONS = frozenset({
    ROLE_EVIDENCE_REVIEW,
    "misplaced_prose_recovered",
    "date_consistency_requires_review",
    "unsupported_url_dropped",
    "sensitive_content_requires_local_review",
    "location_unparsed",
    "location_country_conflict",
})
_OWN = "personal_info."


def replace_resume(stored: Candidate | None, read: Candidate) -> Candidate:
    """A newly read résumé replaces everything read from the old one. The owner's answers stay, and so does
    every contact detail they entered or confirmed; the résumé only fills the empty ones."""
    if stored is None:
        return read.model_copy(update={"intake_status": "in_review"})
    info, confirmed = _keep_entered(stored, read.personal_info)
    return read.model_copy(update={
        "candidate_id": stored.candidate_id,
        "revision": stored.revision,
        "master_artifact_id": stored.master_artifact_id,
        "intake_status": "in_review",
        "application_profile": stored.application_profile,
        "personal_info": info,
        "confirmed_fields": confirmed,
    })  # fmt: skip


def _keep_entered(stored: Candidate, read: PersonalInfo) -> tuple[PersonalInfo, frozenset[str]]:
    """``read`` with the stored values the owner confirmed, and which fields are still confirmed."""
    old_place = stored.personal_info.location or Location()
    new_place = read.location or Location()
    info_updates: dict[str, object] = {}
    place_updates: dict[str, object] = {}
    confirmed: set[str] = set()
    for path in stored.confirmed_fields:
        if not path.startswith(_OWN):
            continue
        name = path.removeprefix(_OWN)
        old: BaseModel = stored.personal_info
        new: BaseModel = read
        updates = info_updates
        if name.startswith("location."):
            name, old, new, updates = name.removeprefix("location."), old_place, new_place, place_updates
        if name == "location" or name not in type(old).model_fields:
            continue
        if getattr(old, name) is not None:
            updates[name] = getattr(old, name)
        elif getattr(new, name) is not None:
            continue  # it was empty: the résumé fills it, and the owner has not confirmed that
        confirmed.add(path)
    if place_updates:
        info_updates["location"] = new_place.model_copy(update=place_updates)
    return read.model_copy(update=info_updates), frozenset(confirmed)


def is_preserved_gap(gap: IntakeGap) -> bool:
    """A gap produced by extraction recovery is not recomputed from facts."""
    return gap.reason in _PRESERVED_GAP_REASONS


def _missing_local_facts(candidate: Candidate) -> list[str]:
    facts = candidate.personal_info
    confirmed = candidate.confirmed_fields
    missing = [
        f"personal_info.{key}"
        for key in ("email", "phone_number", "date_of_birth")
        if getattr(facts, key) is None and f"personal_info.{key}" not in confirmed
    ]
    if not candidate.links:
        missing.append("links")
    for key in ("street", "postal_code", "city", "region"):
        value = getattr(facts.location, key) if facts.location is not None else None
        if value is None and f"personal_info.location.{key}" not in confirmed:
            missing.append(f"personal_info.location.{key}")
    return missing


def _unknown_dates(candidate: Candidate) -> list[str]:
    fields: list[str] = []
    for kind, _, row in candidate.entities():
        if not isinstance(row, (Position, Education)):
            continue
        if row.start_date is None:
            fields.append(f"{kind}:{entity_id(row)}.start_date")
        if row.end_date is None and not (isinstance(row, Position) and row.is_current is True):
            fields.append(f"{kind}:{entity_id(row)}.end_date")
    return fields


def compute_intake_gaps(
    candidate: Candidate, *, sensitivity_flags: tuple[str, ...] = (), extra_gaps: Sequence[IntakeGap] = ()
) -> list[IntakeGap]:
    result = [
        *(intake_gap(f, "required_fact_missing", blocking=True) for f in candidate.missing_required_fields()),
        *(intake_gap(f, "local_fact_missing") for f in _missing_local_facts(candidate)),
        *(intake_gap(f, "date_precision_unknown") for f in _unknown_dates(candidate)),
        *([intake_gap("resume", "sensitive_content_requires_local_review")] if sensitivity_flags else []),
    ]
    gaps: dict[str, IntakeGap] = {}
    for gap in (*result, *extra_gaps):
        gaps.setdefault(gap.gap_id, gap)
    return list(gaps.values())


def build_review_readiness_snapshot(candidate: Candidate, review: IntakeReviewState | None) -> ReviewReadinessSnapshot:
    return ReviewReadinessSnapshot(
        base_revision=review.base_revision if review else candidate.revision,
        upfront_facts_reviewed=review.upfront_facts_reviewed if review else False,
        pending_blocking_gap_count=sum(gap.blocking for gap in review.gaps) if review else 0,
    )


def _edited_info(info: PersonalInfo, edit: PersonalInfo, confirmed: set[str]) -> PersonalInfo:
    """The typed fields; each one is the owner's from now on."""
    updates: dict[str, object] = {}
    for name in edit.model_fields_set:
        if name == "date_of_birth":
            raise CandidateInvariantError("review:birth_date_requires_upfront")
        value: object = getattr(edit, name)
        if isinstance(value, Location):
            place = info.location or Location()
            updates[name] = place.model_copy(update={f: getattr(value, f) for f in value.model_fields_set})
            confirmed.update(f"{_OWN}location.{f}" for f in value.model_fields_set)
        else:
            updates[name] = value
            confirmed.add(_OWN + name)
    return info.model_copy(update=updates)


def _edited_profile(profile: ApplicationProfile, edit: ApplicationProfile) -> ApplicationProfile:
    return profile.model_copy(update={name: getattr(edit, name) for name in edit.model_fields_set})


def _acknowledged_gaps(review: IntakeReviewState, patch: ReviewPatchCommand) -> set[str]:
    """The gaps this patch accepts; a missing required fact cannot be waved through."""
    acknowledged = set(patch.acknowledge_gap_ids)
    if acknowledged - {gap.gap_id for gap in review.gaps}:
        raise CandidateInvariantError("review:unknown_gap_id")
    if any(gap.reason == "required_fact_missing" for gap in review.gaps if gap.gap_id in acknowledged):
        raise CandidateInvariantError("review:cannot_acknowledge_required_gap")
    return acknowledged


def apply_human_review_patch(
    candidate: Candidate, review: IntakeReviewState, patch: ReviewPatchCommand
) -> tuple[Candidate, IntakeReviewState]:
    if candidate.candidate_id != patch.candidate_id or candidate.revision != patch.expected_revision:
        raise StaleRevisionError("candidate:stale_review_patch")
    acknowledged = _acknowledged_gaps(review, patch)
    confirmed = set(candidate.confirmed_fields)
    update: dict[str, object] = {}
    if patch.personal_info is not None:
        update["personal_info"] = _edited_info(candidate.personal_info, patch.personal_info, confirmed)
    if patch.application_profile is not None:
        update["application_profile"] = _edited_profile(candidate.application_profile, patch.application_profile)
    update["confirmed_fields"] = frozenset(confirmed)
    result = candidate.model_copy(update=update)

    preserved = tuple(gap for gap in review.gaps if is_preserved_gap(gap))
    gaps = tuple(gap for gap in compute_intake_gaps(result, extra_gaps=preserved) if gap.gap_id not in acknowledged)
    if result.intake_status == "ready" and any(gap.blocking for gap in gaps):
        result = result.model_copy(update={"intake_status": "in_review"})
    return result, review.model_copy(update={"gaps": gaps})


def validate_review_state(candidate: Candidate, review: IntakeReviewState) -> None:
    """Every gap points at something in this profile."""
    entities = {entity_id(row): (kind, row) for kind, _, row in candidate.entities()}
    for gap in review.gaps:
        _check_gap(gap, entities)


def _check_gap(gap: IntakeGap, entities: Mapping[str, tuple[str, object]]) -> None:
    where, _, field = gap.field_key.partition(".")
    if ":" in where:
        kind, _, row_id = where.partition(":")
        entry = entities.get(row_id)
        if entry is None or entry[0] != kind or field not in getattr(type(entry[1]), "model_fields", {}):
            raise CandidateInvariantError("review:invalid_gap_reference")
    elif gap.field_key not in {"resume", "professional_summary", "interests", *ENTITY_COLLECTIONS.values()}:
        fields = {"personal_info": PersonalInfo.model_fields, "application_profile": ApplicationProfile.model_fields}
        known = fields.get(where, {})
        if where == "personal_info" and field.startswith("location."):
            known, field = Location.model_fields, field.removeprefix("location.")
        if field not in known:
            raise CandidateInvariantError("review:invalid_gap_field")
