"""Synthetic Candidate v2 invariants, merge rules and review authority."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from pydantic import ValidationError

from job_automation.candidate.extraction import map_extracted_resume
from job_automation.candidate.intake_contracts import (
    ExtractedResume,
    IntakeReviewState,
    ReviewPatchCommand,
    UpsertEntity,
)
from job_automation.candidate.merge import (
    apply_human_review_patch,
    build_review_readiness_snapshot,
    compute_intake_gaps,
    merge_candidate,
    validate_review_state,
)
from job_automation.candidate.models import (
    AmbiguityResolution,
    ApplicationProfile,
    Candidate,
    ConflictResolution,
    Credential,
    Education,
    IntakeGap,
    Link,
    Location,
    MergeAmbiguity,
    MergeConflict,
    PersonalInfo,
    Position,
    Project,
    ReviewReadinessSnapshot,
    WorkAuthorization,
    is_prose_employment_type,
)
from job_automation.shared.errors import CandidateInvariantError, CandidateNotReadyError
from job_automation.shared.ids import stable_id
from job_automation.skills.models import CandidateSkill

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)


def _position(**overrides: object) -> Position:
    data: dict[str, object] = {
        "position_id": "pos-1",
        "title": "Developer",
        "employment_type": "Co-op",
        "location": "Toronto, ON",
        "start_date": "2024-02",
        "end_date": "2024-05",
        "is_current": False,
        "highlights": ["Cut review time from 4 hours to 2."],
    }
    data.update(overrides)
    return Position.model_validate(data)


def _candidate(**overrides: object) -> Candidate:
    data: dict[str, object] = {
        "candidate_id": "cand-1",
        "revision": 2,
        "schema_version": 2,
        "personal_info": {
            "first_name": "Maya",
            "last_name": "Lin",
            "location": {"city": "Toronto", "region": "ON", "country": "Canada"},
        },
        "employment": [{"employment_id": "emp-1", "company": "Harbor Tools", "positions": [_position()]}],
        "skills": [
            {
                "candidate_skill_id": "csk-1",
                "name": "Python",
                "source_category": "Languages",
                "position_ids": ["pos-1"],
            }
        ],
    }
    data.update(overrides)
    return Candidate.model_validate(data)


def _review(candidate: Candidate, **overrides: object) -> IntakeReviewState:
    data: dict[str, object] = {
        "base_revision": candidate.revision,
        "upfront_facts_reviewed": True,
        "gaps": (),
        "ambiguities": (),
        "conflicts": (),
    }
    data.update(overrides)
    return IntakeReviewState.model_validate(data)


def test_location_has_exactly_six_owner_facing_fields() -> None:
    location = Location(street="42 Harbor Street", unit="3B", city="Toronto", region="ON", postal_code="M5V 1A1")
    assert set(location.model_dump()) == {"street", "unit", "city", "region", "postal_code", "country"}
    with pytest.raises(ValidationError):
        Location.model_validate({"street_number": 42})


def test_position_rejects_prose_employment_type_and_current_with_end_date() -> None:
    assert is_prose_employment_type("Built checks and measured review time.")
    with pytest.raises(CandidateInvariantError, match="position.employment_type:invalid_prose"):
        _position(employment_type="Built checks and measured review time.")
    with pytest.raises(CandidateInvariantError, match="position.is_current:end_date_conflict"):
        _position(is_current=True, end_date="2024-05")


def test_dated_entities_reject_reversed_ranges() -> None:
    with pytest.raises(CandidateInvariantError, match="date_range:invalid_order"):
        _position(start_date="2025-01", end_date="2024-01")
    with pytest.raises(CandidateInvariantError, match="date_range:invalid_order"):
        Education(education_id="edu-1", institution="Harbor College", start_date="2025", end_date="2024")


def test_link_requires_absolute_http_url() -> None:
    assert Link(link_id="lnk-1", type="Portfolio", url="https://maya.example.invalid/work").url
    with pytest.raises(CandidateInvariantError, match="link.url:invalid_scheme"):
        Link(link_id="lnk-2", type="Broken", url="ftp://maya.example.invalid/cv")


def test_candidate_validates_four_way_skill_references() -> None:
    with pytest.raises(CandidateInvariantError, match="candidate.skills:invalid_entity_reference"):
        _candidate(
            skills=[CandidateSkill(candidate_skill_id="csk-1", name="Python", education_ids=["edu-missing"])]
        )
    candidate = _candidate(
        education=[Education(education_id="edu-1", institution="Harbor College")],
        skills=[CandidateSkill(candidate_skill_id="csk-1", name="Python", education_ids=["edu-1"])],
    )
    assert candidate.skills[0].education_ids == ["edu-1"]


def test_candidate_rejects_v1_shape_and_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        Candidate.model_validate({"candidate_id": "cand-1", "schema_version": 1})
    with pytest.raises(ValidationError):
        Candidate.model_validate({"candidate_id": "cand-1", "interests": {"items": ["x"]}})


def test_total_experience_years_uses_derived_current_flag() -> None:
    candidate = _candidate(
        employment=[
            {
                "employment_id": "emp-1",
                "company": "Harbor Tools",
                "positions": [_position(start_date="2025-06", end_date=None, is_current=True)],
            }
        ]
    )
    assert candidate.total_experience_years(date(2026, 12, 6)) == pytest.approx(18 / 12)


def test_confirm_ready_requires_snapshot_and_marks_interests() -> None:
    candidate = _candidate(intake_status="in_review", interests=["Developer tooling"])
    ready = candidate.confirm_ready(
        NOW,
        review_state=ReviewReadinessSnapshot(
            base_revision=candidate.revision,
            upfront_facts_reviewed=True,
            pending_blocking_gap_count=0,
            pending_ambiguity_count=0,
            pending_conflict_count=0,
        ),
    )
    assert ready.intake_status == "ready"
    assert "interests" in ready.confirmed_fields
    assert "personal_info.first_name" in ready.confirmed_fields
    with pytest.raises(CandidateNotReadyError, match="candidate:review_incomplete"):
        _candidate(personal_info={"first_name": "Maya"}).confirm_ready(
            NOW,
            review_state=ReviewReadinessSnapshot(
                base_revision=2,
                upfront_facts_reviewed=True,
                pending_blocking_gap_count=0,
                pending_ambiguity_count=0,
                pending_conflict_count=0,
            ),
        )


def test_compute_intake_gaps_flags_missing_dates_and_sensitivity() -> None:
    candidate = _candidate(
        projects=[Project(project_id="proj-1", name="Verifier")],
    )
    gaps = compute_intake_gaps(candidate, sensitivity_flags=("hard_pii_redacted",))
    reasons = {gap.reason for gap in gaps}
    assert "date_precision_unknown" in reasons
    assert "sensitive_content_requires_local_review" in reasons
    assert any(gap.field_key == "project:proj-1.start_date" for gap in gaps)


def test_merge_creates_candidate_and_unions_skill_evidence() -> None:
    incoming = _candidate(
        revision=0,
        projects=[Project(project_id="proj-1", name="Verifier", start_date="2024-04")],
        skills=[
            CandidateSkill(
                candidate_skill_id="csk-1", name="Python", position_ids=["pos-1"], project_ids=["proj-1"]
            ),
            CandidateSkill(candidate_skill_id="csk-2", name="SQL", project_ids=["proj-1"]),
        ],
    )
    merged = merge_candidate(None, incoming)
    assert merged.candidate.intake_status == "in_review"
    assert merged.candidate.employment[0].positions[0].position_id == "pos-1"
    python = next(skill for skill in merged.candidate.skills if skill.name == "Python")
    assert python.position_ids == ["pos-1"]
    assert python.project_ids == ["proj-1"]
    assert merged.review.base_revision == merged.candidate.revision


def test_confirmed_field_difference_becomes_a_pending_conflict() -> None:
    existing = _candidate(confirmed_fields={"position:pos-1.highlights"})
    incoming = _candidate(
        revision=0,
        employment=[
            {
                "employment_id": "emp-1",
                "company": "Harbor Tools",
                "positions": [_position(highlights=["Different bullet."])],
            }
        ],
    )
    merged = merge_candidate(existing, incoming, existing_review=_review(existing))
    position = merged.candidate.employment[0].positions[0]
    assert position.highlights == ["Cut review time from 4 hours to 2."]
    conflict = merged.review.conflicts[0]
    assert conflict.field_key == "position:pos-1.highlights"
    assert conflict.value_type == "string_list"
    assert conflict.existing_value == ["Cut review time from 4 hours to 2."]
    assert conflict.incoming_value == ["Different bullet."]
    assert conflict.target_entity_id == "pos-1"


def test_confirmed_end_date_and_ongoing_reimport_becomes_a_conflict() -> None:
    existing = _candidate(confirmed_fields={"position:pos-1.end_date"})
    incoming = _candidate(
        revision=0,
        employment=[
            {
                "employment_id": "emp-1",
                "company": "Harbor Tools",
                "positions": [_position(end_date=None, is_current=True)],
            }
        ],
    )
    merged = merge_candidate(existing, incoming, existing_review=_review(existing))
    position = merged.candidate.employment[0].positions[0]
    assert (position.end_date, position.is_current) == ("2024-05", False)
    conflict = next(item for item in merged.review.conflicts if item.field_key == "position:pos-1.end_date")
    assert (conflict.existing_value, conflict.incoming_value) == ("2024-05", None)


def test_confirmed_project_end_date_and_ongoing_reimport_becomes_a_conflict() -> None:
    existing = _candidate(
        projects=[
            Project(
                project_id="proj-1",
                name="Verifier",
                start_date="2024-04",
                end_date="2024-06",
                is_current=False,
            )
        ],
        confirmed_fields={"project:proj-1.end_date"},
    )
    incoming = _candidate(
        revision=0,
        projects=[Project(project_id="proj-new", name="Verifier", start_date="2024-04", is_current=True)],
        skills=[],
    )
    merged = merge_candidate(existing, incoming, existing_review=_review(existing))
    project = merged.candidate.projects[0]
    assert (project.end_date, project.is_current) == ("2024-06", False)
    conflict = next(item for item in merged.review.conflicts if item.field_key == "project:proj-1.end_date")
    assert (conflict.existing_value, conflict.incoming_value) == ("2024-06", None)


def test_accepting_end_date_conflict_derives_is_current() -> None:
    existing = _candidate(intake_status="in_review")
    conflict = MergeConflict(
        conflict_id=stable_id("conflict", "position:pos-1.end_date"),
        target_entity_id="pos-1",
        field_key="position:pos-1.end_date",
        value_type="string",
        existing_value="2024-05",
        incoming_value=None,
    )
    review = _review(existing, conflicts=(conflict,))
    patched, updated = apply_human_review_patch(
        existing,
        review,
        ReviewPatchCommand(
            candidate_id="cand-1",
            expected_revision=2,
            conflict_resolutions=(
                ConflictResolution(conflict_id=conflict.conflict_id, action="accept_incoming"),
            ),
        ),
        now=NOW,
    )
    position = patched.employment[0].positions[0]
    assert (position.end_date, position.is_current) == (None, True)
    assert updated.conflicts[0].resolution_status == "accepted_incoming"


def test_human_upsert_of_current_flag_clears_the_end_date() -> None:
    existing = _candidate(intake_status="in_review")
    patched, _ = apply_human_review_patch(
        existing,
        _review(existing),
        ReviewPatchCommand(
            candidate_id="cand-1",
            expected_revision=2,
            upsert_entities=(
                UpsertEntity(
                    entity=Position(position_id="pos-1", title="Developer", is_current=True),
                    parent_entity_id="emp-1",
                ),
            ),
        ),
        now=NOW,
    )
    position = patched.employment[0].positions[0]
    assert (position.end_date, position.is_current) == (None, True)


def test_human_upsert_clearing_end_date_makes_the_role_current() -> None:
    existing = _candidate(intake_status="in_review")
    patched, _ = apply_human_review_patch(
        existing,
        _review(existing),
        ReviewPatchCommand(
            candidate_id="cand-1",
            expected_revision=2,
            upsert_entities=(
                UpsertEntity(
                    entity=Position(position_id="pos-1", title="Developer", end_date=None),
                    parent_entity_id="emp-1",
                ),
            ),
        ),
        now=NOW,
    )
    position = patched.employment[0].positions[0]
    assert (position.end_date, position.is_current) == (None, True)


def test_confirmed_current_and_incoming_date_keep_both_conflicts() -> None:
    existing = _candidate(
        employment=[
            {
                "employment_id": "emp-1",
                "company": "Harbor Tools",
                "positions": [_position(end_date=None, is_current=True)],
            }
        ],
        confirmed_fields={"position:pos-1.is_current"},
    )
    incoming = _candidate(
        revision=0,
        employment=[
            {
                "employment_id": "emp-1",
                "company": "Harbor Tools",
                "positions": [_position(end_date="2024-07")],
            }
        ],
        skills=[],
    )
    merged = merge_candidate(existing, incoming, existing_review=_review(existing))
    position = merged.candidate.employment[0].positions[0]
    assert (position.end_date, position.is_current) == (None, True)
    conflicts = {item.field_key: (item.existing_value, item.incoming_value) for item in merged.review.conflicts}
    assert conflicts["position:pos-1.is_current"] == (True, False)
    assert conflicts["position:pos-1.end_date"] == (None, "2024-07")


def test_explicit_empty_collection_preserves_confirmed_entries_with_a_notice() -> None:
    existing = _candidate(confirmed_fields={"employment:emp-1.company"})
    incoming = _candidate(revision=0, employment=[], skills=[])
    merged = merge_candidate(existing, incoming, existing_review=_review(existing))
    assert merged.candidate.employment
    assert any(gap.reason == "explicit_empty_kept_existing" for gap in merged.review.gaps)


def test_interests_merge_as_a_flat_list_and_respect_confirmation() -> None:
    existing = _candidate(interests=["Developer tooling"])
    incoming = _candidate(revision=0, interests=["Automated testing"])
    merged = merge_candidate(existing, incoming, existing_review=_review(existing))
    assert merged.candidate.interests == ["Automated testing"]
    confirmed = _candidate(interests=["Developer tooling"], confirmed_fields={"interests"})
    conflicted = merge_candidate(confirmed, incoming, existing_review=_review(confirmed))
    assert conflicted.candidate.interests == ["Developer tooling"]
    assert conflicted.review.conflicts[0].field_key == "interests"
    assert conflicted.review.conflicts[0].value_type == "string_list"


def test_extraction_gaps_are_preserved_across_review_patches() -> None:
    existing = _candidate()
    legacy = IntakeGap(
        gap_id=stable_id("gap", "position:pos-1.title", "legacy_field_retired:normalized_title"),
        field_key="position:pos-1.title",
        reason="legacy_field_retired:normalized_title",
        blocking=True,
        detail="Developer II",
    )
    review = _review(existing, gaps=(legacy,))
    patched, updated = apply_human_review_patch(
        existing,
        review,
        ReviewPatchCommand(candidate_id="cand-1", expected_revision=2, professional_summary="Local tooling."),
        now=NOW,
    )
    assert patched.professional_summary == "Local tooling."
    assert legacy.gap_id in {gap.gap_id for gap in updated.gaps}
    assert all(gap.gap_id != "gap-missing" for gap in updated.gaps)


def test_acknowledging_gaps_rejects_unknown_and_required_ids() -> None:
    existing = _candidate(intake_status="in_review")
    date_gap = IntakeGap(
        gap_id=stable_id("gap", "project:proj-1.start_date", "date_precision_unknown"),
        field_key="project:proj-1.start_date",
        reason="date_precision_unknown",
        blocking=False,
    )
    review = _review(existing, gaps=(date_gap,))
    patched, updated = apply_human_review_patch(
        existing,
        review,
        ReviewPatchCommand(
            candidate_id="cand-1", expected_revision=2, acknowledge_gap_ids=(date_gap.gap_id,)
        ),
        now=NOW,
    )
    assert date_gap.gap_id not in {gap.gap_id for gap in updated.gaps}
    assert patched.intake_status == "in_review"
    with pytest.raises(CandidateInvariantError, match="review:unknown_gap_id"):
        apply_human_review_patch(
            existing,
            review,
            ReviewPatchCommand(candidate_id="cand-1", expected_revision=2, acknowledge_gap_ids=("gap-missing",)),
            now=NOW,
        )
    required = IntakeGap(
        gap_id=stable_id("gap", "personal_info.first_name", "required_fact_missing"),
        field_key="personal_info.first_name",
        reason="required_fact_missing",
        blocking=True,
    )
    with pytest.raises(CandidateInvariantError, match="review:cannot_acknowledge_required_gap"):
        apply_human_review_patch(
            _candidate(personal_info={"last_name": "Lin", "location": {"country": "Canada"}}),
            _review(
                _candidate(personal_info={"last_name": "Lin", "location": {"country": "Canada"}}),
                gaps=(required,),
            ),
            ReviewPatchCommand(
                candidate_id="cand-1", expected_revision=2, acknowledge_gap_ids=(required.gap_id,)
            ),
            now=NOW,
        )


def test_conflict_resolution_accepts_incoming_value() -> None:
    existing = _candidate(confirmed_fields={"position:pos-1.title"})
    conflict = MergeConflict(
        conflict_id=stable_id("conflict", "position:pos-1.title"),
        target_entity_id="pos-1",
        field_key="position:pos-1.title",
        value_type="string",
        existing_value="Developer",
        incoming_value="Senior Developer",
    )
    review = _review(existing, conflicts=(conflict,))
    patched, updated = apply_human_review_patch(
        existing,
        review,
        ReviewPatchCommand(
            candidate_id="cand-1",
            expected_revision=2,
            conflict_resolutions=(
                ConflictResolution(conflict_id=conflict.conflict_id, action="accept_incoming"),
            ),
        ),
        now=NOW,
    )
    assert patched.employment[0].positions[0].title == "Senior Developer"
    assert updated.conflicts[0].resolution_status == "accepted_incoming"
    assert updated.conflicts[0].resolved_at == NOW


def test_human_upsert_and_delete_keep_skill_references_consistent() -> None:
    existing = _candidate()
    review = _review(existing)
    added = apply_human_review_patch(
        existing,
        review,
        ReviewPatchCommand(
            candidate_id="cand-1",
            expected_revision=2,
            upsert_entities=(
                UpsertEntity(
                    entity=Education(
                        education_id="edu-1", institution="Harbor College", start_date="2023-09", end_date="2027-09"
                    )
                ),
            ),
        ),
        now=NOW,
    )[0]
    assert added.education[0].institution == "Harbor College"
    deleted = apply_human_review_patch(
        added,
        review.model_copy(update={"base_revision": added.revision}),
        ReviewPatchCommand(
            candidate_id="cand-1", expected_revision=added.revision, delete_entity_ids=("emp-1",)
        ),
        now=NOW,
    )[0]
    assert deleted.employment == []
    assert deleted.skills[0].position_ids == []
    assert deleted.confirmed_fields & {"employment"}


def test_informational_gaps_do_not_count_as_pending_review_items() -> None:
    candidate = _candidate()
    informational = IntakeGap(
        gap_id=stable_id("gap", "personal_info.email", "local_fact_missing"),
        field_key="personal_info.email",
        reason="local_fact_missing",
        blocking=False,
    )
    assert IntakeReviewState(base_revision=2, gaps=(informational,)).has_pending_items is False
    blocking = informational.model_copy(update={"gap_id": "gap-blocking", "blocking": True})
    assert IntakeReviewState(base_revision=2, gaps=(blocking,)).has_pending_items is True
    readiness = build_review_readiness_snapshot(
        candidate, IntakeReviewState(base_revision=2, gaps=(blocking,))
    )
    assert readiness.pending_blocking_gap_count == 1


def test_review_state_rejects_dangling_gap_reference() -> None:
    candidate = _candidate()
    gap = IntakeGap(
        gap_id=stable_id("gap", "position:pos-9.start_date", "date_precision_unknown"),
        field_key="position:pos-9.start_date",
        reason="date_precision_unknown",
        blocking=False,
    )
    with pytest.raises(CandidateInvariantError, match="review:invalid_gap_reference"):
        validate_review_state(candidate, _review(candidate, gaps=(gap,)))
    assert build_review_readiness_snapshot(candidate, _review(candidate)).pending_blocking_gap_count == 0


def test_personal_info_requires_valid_email_and_country_scope() -> None:
    with pytest.raises(CandidateInvariantError, match="personal_info.email:invalid_syntax"):
        PersonalInfo(email="not-an-email")
    with pytest.raises(CandidateInvariantError, match="application_profile.work_authorizations:duplicate_country"):
        Candidate.model_validate(
            {
                "candidate_id": "cand-1",
                "application_profile": {
                    "work_authorizations": [
                        {"country_code": "CA", "authorized": True, "confirmed_at": NOW.isoformat()},
                        {"country_code": "CA", "authorized": False, "confirmed_at": NOW.isoformat()},
                    ]
                },
            }
        )


def test_credential_and_education_accept_nullable_owner_fields() -> None:
    credential = Credential(credential_id="cred-1", name="Data Workshop", issuer=None, date="2025-11")
    assert credential.description is None
    education = Education(education_id="edu-1", institution="Harbor College", program=None, credential=None)
    assert education.end_date_status is None


def test_profile_values_are_derived_and_sensitive_model_errors_hide_input() -> None:
    facts = PersonalInfo(first_name="Mina", last_name="Example")
    candidate = Candidate(candidate_id="c", personal_info=facts)
    assert facts.effective_preferred_name == "Mina Example"
    assert facts.model_copy(update={"first_name": "Ari"}).effective_preferred_name == "Ari Example"
    assert candidate.evaluate_age_eligibility(18, NOW.date()) is None
    with pytest.raises(CandidateInvariantError, match="minimum_age:nonpositive"):
        candidate.evaluate_age_eligibility(0, NOW.date())
    adult = candidate.model_copy(
        update={"personal_info": facts.model_copy(update={"date_of_birth": date(2000, 1, 1)})}
    )
    assert adult.evaluate_age_eligibility(18, NOW.date()) is True
    assert adult.evaluate_age_eligibility(30, NOW.date()) is False
    assert "age" not in facts.model_dump()
    assert ApplicationProfile().availability == "immediate"
    assert ApplicationProfile(notice_period_days=10).availability == "notice_period"
    assert ApplicationProfile(available_from="2027-01").availability == "specific_date"
    assert "availability" not in ApplicationProfile().model_dump()
    for forbidden in ("willingness", "sponsorship_default", "eeo_declined"):
        with pytest.raises(ValidationError):
            ApplicationProfile.model_validate({forbidden: "synthetic"})
    with pytest.raises(ValidationError) as caught:
        PersonalInfo.model_validate({"date_of_birth": "SYNTHETIC_PRIVATE"})
    assert "SYNTHETIC_PRIVATE" not in str(caught.value)
    with pytest.raises(ValidationError) as caught:
        WorkAuthorization.model_validate(
            {
                "source": "search_assumed",
                "country_code": "CA",
                "authorized": True,
                "confirmed_at": NOW,
            }
        )
    assert "search_assumed" not in str(caught.value)
    with pytest.raises(CandidateInvariantError, match="invalid_iso_code"):
        WorkAuthorization(country_code="ZZ", authorized=True, confirmed_at=NOW)


@pytest.mark.parametrize(
    ("model", "payload"),
    [
        (CandidateSkill, {"candidate_skill_id": "s", "name": "Demo", "proficiency": "synthetic"}),
        (Position, {"position_id": "p", "title": "Demo", "skill_ids": ["s"]}),
        (Project, {"project_id": "p", "name": "Demo", "skill_ids": ["s"]}),
    ],
)
def test_skill_relationships_have_one_owner(
    model: type[CandidateSkill] | type[Position] | type[Project],
    payload: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        model.model_validate(payload)
    with pytest.raises(CandidateInvariantError, match="invalid_entity_reference"):
        Candidate(candidate_id="c", skills=[CandidateSkill(candidate_skill_id="s", name="Demo", position_ids=["p"])])


def test_candidate_skill_and_employment_lookup_helpers() -> None:
    candidate = _candidate(
        projects=[Project(project_id="proj-1", name="Verifier", position_id="pos-1")],
        skills=[
            CandidateSkill(
                candidate_skill_id="csk-1", name="Python", position_ids=["pos-1"], project_ids=["proj-1"]
            ),
            CandidateSkill(candidate_skill_id="csk-2", name="SQL", project_ids=["proj-1"]),
        ],
    )
    assert [skill.candidate_skill_id for skill in candidate.skills_for_position("pos-1")] == ["csk-1"]
    assert [skill.candidate_skill_id for skill in candidate.skills_for_project("proj-1")] == ["csk-1", "csk-2"]
    employer = candidate.employment_for_position("pos-1")
    assert employer is not None and employer.employment_id == "emp-1"
    assert candidate.employment_for_position("pos-missing") is None


def test_confirmation_rejects_draft_and_unknown_experience_is_distinct_from_zero() -> None:
    draft = Candidate(candidate_id="c")
    with pytest.raises(CandidateNotReadyError):
        draft.confirm_ready(NOW, review_state=build_review_readiness_snapshot(draft, None))
    assert draft.total_experience_years(NOW.date()) is None
    assert (
        draft.model_copy(update={"confirmed_fields": frozenset({"employment"})}).total_experience_years(NOW.date())
        == 0.0
    )


def _v2_profile(**raw: object) -> Candidate:
    return map_extracted_resume(ExtractedResume.model_validate(raw))


def test_clears_and_tombstones_survive_reimport_and_remove_associations() -> None:
    current = _candidate(
        intake_status="ready",
        professional_summary="Original summary",
        confirmed_fields={"professional_summary", "personal_info.location.country", "employment:emp-1.company"},
    )
    review = _review(current)
    role_id = current.employment[0].positions[0].position_id
    updated, review = apply_human_review_patch(
        current,
        review,
        ReviewPatchCommand(
            candidate_id=current.candidate_id,
            expected_revision=current.revision,
            clear_fields=("professional_summary", "personal_info.location.country"),
            delete_entity_ids=(role_id,),
        ),
        now=NOW,
    )
    assert updated.intake_status == "in_review"
    assert not updated.skills[0].position_ids
    replay = merge_candidate(
        updated,
        _v2_profile(
            professional_summary="Original summary",
            experience=[
                {
                    "company": "Harbor Tools",
                    "title": "Developer",
                    "start_date": "2024-02",
                    "skills": ["Python"],
                }
            ],
        ),
        existing_review=review,
    )
    assert replay.candidate.professional_summary is None
    assert replay.candidate.employment[0].positions == []
    assert not replay.review.conflicts
    assert any(gap.blocking and gap.field_key == "personal_info.location.country" for gap in replay.review.gaps)


def test_deleting_resolved_position_clears_pending_project_ambiguity_and_rejects_dangling_position() -> None:
    current = _candidate(
        projects=[Project(project_id="proj-existing", name="Sample", start_date="2024-02")],
        confirmed_fields={"employment:emp-1.company"},
    )
    review = _review(current)
    role_id = current.employment[0].positions[0].position_id
    merged = merge_candidate(
        current,
        _v2_profile(
            experience=[{"company": "Harbor Tools", "title": "Developer", "start_date": "2024-04"}],
            projects=[
                {
                    "name": "Sample",
                    "start_date": "2024-04",
                    "position": {"company": "Harbor Tools", "title": "Developer", "start_date": "2024-04"},
                },
            ],
        ),
        existing_review=review,
    )
    pos_amb = next(item for item in merged.review.ambiguities if item.entity_kind == "position")
    after_pos, review_after_pos = apply_human_review_patch(
        merged.candidate,
        merged.review,
        ReviewPatchCommand(
            candidate_id=current.candidate_id,
            expected_revision=current.revision,
            ambiguity_resolutions=(
                AmbiguityResolution(
                    ambiguity_id=pos_amb.ambiguity_id,
                    action="merge_into_existing",
                    target_entity_id=role_id,
                ),
            ),
        ),
        now=NOW,
    )
    pending_proj = next(item for item in review_after_pos.ambiguities if item.entity_kind == "project")
    assert isinstance(pending_proj.incoming_entity, Project)
    assert pending_proj.incoming_entity.position_id == role_id
    original_fields = set(pending_proj.incoming_entity.model_fields_set)

    deleted, review_after_delete = apply_human_review_patch(
        after_pos,
        review_after_pos,
        ReviewPatchCommand(
            candidate_id=current.candidate_id,
            expected_revision=current.revision,
            delete_entity_ids=(role_id,),
        ),
        now=NOW,
    )
    assert all(item.resolved_target_id != role_id for item in review_after_delete.ambiguities)
    remaining_proj = next(item for item in review_after_delete.ambiguities if item.entity_kind == "project")
    assert isinstance(remaining_proj.incoming_entity, Project)
    assert remaining_proj.incoming_entity.position_id is None
    assert remaining_proj.incoming_entity.model_fields_set == original_fields
    validate_review_state(deleted, review_after_delete)

    dangling_review = IntakeReviewState(
        base_revision=deleted.revision,
        ambiguities=(
            MergeAmbiguity(
                ambiguity_id="amb-dangling-pos",
                entity_kind="project",
                candidate_entity_ids=["proj-existing"],
                incoming_entity=Project(project_id="proj-incoming", name="Sample", position_id="pos-missing"),
            ),
        ),
    )
    with pytest.raises(CandidateInvariantError, match="invalid_ambiguity_position"):
        validate_review_state(deleted, dangling_review)


def test_deleting_project_drops_dangling_linked_project_ids_on_remaining_ambiguities() -> None:
    current = _candidate(
        projects=[
            Project(project_id="proj-direct", name="Direct", start_date="2024-02"),
            Project(project_id="proj-existing", name="Sample", start_date="2024-02"),
        ],
    )
    review = _review(current)
    merged = merge_candidate(
        current,
        _v2_profile(
            experience=[{"company": "Harbor Tools", "title": "Developer", "start_date": "2024-04"}],
            projects=[
                {
                    "name": "Sample",
                    "start_date": "2024-04",
                    "position": {"company": "Harbor Tools", "title": "Developer", "start_date": "2024-04"},
                },
                {
                    "name": "Direct",
                    "start_date": "2024-02",
                    "position": {"company": "Harbor Tools", "title": "Developer", "start_date": "2024-04"},
                },
            ],
        ),
        existing_review=review,
    )
    pos_amb = next(item for item in merged.review.ambiguities if item.entity_kind == "position")
    proj_amb = next(item for item in merged.review.ambiguities if item.entity_kind == "project")
    assert isinstance(proj_amb.incoming_entity, Project)
    incoming_proj_id = proj_amb.incoming_entity.project_id
    assert set(pos_amb.linked_project_ids) == {incoming_proj_id, "proj-direct"}

    after_pending_delete, review_after_pending = apply_human_review_patch(
        merged.candidate,
        merged.review,
        ReviewPatchCommand(
            candidate_id=current.candidate_id,
            expected_revision=current.revision,
            delete_entity_ids=("proj-existing", "proj-direct"),
        ),
        now=NOW,
    )
    pos_after = next(item for item in review_after_pending.ambiguities if item.entity_kind == "position")
    assert pos_after.linked_project_ids == ()
    validate_review_state(after_pending_delete, review_after_pending)


def test_skill_ambiguity_remaps_prunes_merges_and_validates_live_references() -> None:
    current = _candidate(
        projects=[Project(project_id="proj-live", name="Alpha", start_date="2024-02")],
        skills=[
            CandidateSkill(
                candidate_skill_id="csk-a",
                name="Python",
                position_ids=["pos-1"],
                project_ids=["proj-live"],
            ),
            CandidateSkill(candidate_skill_id="csk-b", name="Python "),
        ],
    )
    review = _review(current)
    merged = merge_candidate(
        current,
        _v2_profile(
            experience=[
                {
                    "company": "Harbor Tools",
                    "title": "Developer",
                    "start_date": "2024-02",
                    "skills": ["Python"],
                },
            ],
        ),
        existing_review=review,
    )
    skill_amb = next(item for item in merged.review.ambiguities if item.entity_kind == "skill")
    assert isinstance(skill_amb.incoming_entity, CandidateSkill)
    assert skill_amb.incoming_entity.position_ids == ["pos-1"]
    validate_review_state(merged.candidate, merged.review)

    resolved_skill, _ = apply_human_review_patch(
        merged.candidate,
        merged.review,
        ReviewPatchCommand(
            candidate_id=current.candidate_id,
            expected_revision=current.revision,
            ambiguity_resolutions=(
                AmbiguityResolution(
                    ambiguity_id=skill_amb.ambiguity_id,
                    action="merge_into_existing",
                    target_entity_id="csk-a",
                ),
            ),
        ),
        now=NOW,
    )
    merged_skill = next(s for s in resolved_skill.skills if s.candidate_skill_id == "csk-a")
    assert merged_skill.position_ids == ["pos-1"]
    assert merged_skill.project_ids == ["proj-live"]

    after_emp_del, review_after_emp_del = apply_human_review_patch(
        merged.candidate,
        merged.review,
        ReviewPatchCommand(
            candidate_id=current.candidate_id,
            expected_revision=current.revision,
            delete_entity_ids=("emp-1", "proj-live"),
        ),
        now=NOW,
    )
    pruned_amb = next(item for item in review_after_emp_del.ambiguities if item.entity_kind == "skill")
    assert isinstance(pruned_amb.incoming_entity, CandidateSkill)
    assert pruned_amb.incoming_entity.position_ids == []
    assert pruned_amb.incoming_entity.project_ids == []
    validate_review_state(after_emp_del, review_after_emp_del)

    for bad_skill in (
        CandidateSkill(candidate_skill_id="csk-bad-pos", name="Python", position_ids=["pos-missing"]),
        CandidateSkill(candidate_skill_id="csk-bad-proj", name="Python", project_ids=["proj-missing"]),
        CandidateSkill(candidate_skill_id="csk-dup", name="Python", position_ids=["pos-1", "pos-1"]),
    ):
        bad_review = IntakeReviewState(
            base_revision=current.revision,
            ambiguities=(
                MergeAmbiguity(
                    ambiguity_id="amb-bad-skill",
                    entity_kind="skill",
                    candidate_entity_ids=["csk-a", "csk-b"],
                    incoming_entity=bad_skill,
                ),
            ),
        )
        with pytest.raises(CandidateInvariantError, match="review:invalid_ambiguity_skill_reference"):
            validate_review_state(current, bad_review)


def test_entity_scoped_merge_conflict_requires_matching_target_entity_id() -> None:
    with pytest.raises(CandidateInvariantError, match="merge_conflict:invalid_field_key"):
        MergeConflict(
            conflict_id="c-missing-target",
            target_entity_id=None,
            field_key="position:pos-1.title",
            value_type="string",
            existing_value="A",
            incoming_value="B",
        )


def test_deleting_entity_prunes_preserved_entity_scoped_gaps_only() -> None:
    resume_gap = IntakeGap(
        gap_id=stable_id("gap", "resume", "sensitive_content_requires_local_review"),
        field_key="resume",
        reason="sensitive_content_requires_local_review",
        blocking=False,
    )
    prose_gap = IntakeGap(
        gap_id=stable_id("gap", "position:pos-1.employment_type", "misplaced_prose_recovered"),
        field_key="position:pos-1.employment_type",
        reason="misplaced_prose_recovered",
        blocking=True,
        detail="Built checks.",
    )
    existing_pos = _candidate()
    patched_pos, updated_pos = apply_human_review_patch(
        existing_pos,
        _review(existing_pos, gaps=(prose_gap, resume_gap)),
        ReviewPatchCommand(
            candidate_id="cand-1",
            expected_revision=2,
            delete_entity_ids=("pos-1",),
        ),
        now=NOW,
    )
    pos_gap_ids = {gap.gap_id for gap in updated_pos.gaps}
    assert prose_gap.gap_id not in pos_gap_ids
    assert resume_gap.gap_id in pos_gap_ids
    validate_review_state(patched_pos, updated_pos)

    legacy_gap = IntakeGap(
        gap_id=stable_id("gap", "position:pos-1.title", "legacy_field_retired:normalized_title"),
        field_key="position:pos-1.title",
        reason="legacy_field_retired:normalized_title",
        blocking=True,
        detail="Developer II",
    )
    existing_emp = _candidate()
    patched_emp, updated_emp = apply_human_review_patch(
        existing_emp,
        _review(existing_emp, gaps=(legacy_gap, resume_gap)),
        ReviewPatchCommand(
            candidate_id="cand-1",
            expected_revision=2,
            delete_entity_ids=("emp-1",),
        ),
        now=NOW,
    )
    emp_gap_ids = {gap.gap_id for gap in updated_emp.gaps}
    assert legacy_gap.gap_id not in emp_gap_ids
    assert resume_gap.gap_id in emp_gap_ids
    validate_review_state(patched_emp, updated_emp)
