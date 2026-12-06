"""Offline domain and merge acceptance with restart-equivalent JSON roundtrips."""

from datetime import UTC, date, datetime

import pytest
from pydantic import ValidationError

from job_automation.candidate.dates import parse_partial_date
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
    merge_candidate,
    validate_review_state,
)
from job_automation.candidate.models import (
    AmbiguityResolution,
    ApplicationProfile,
    Candidate,
    ConflictResolution,
    Location,
    MergeAmbiguity,
    MergeConflict,
    PersonalInfo,
    Position,
    Project,
    WorkAuthorization,
)
from job_automation.shared.errors import CandidateInvariantError, CandidateNotReadyError
from job_automation.skills.models import CandidateSkill

_NOW = datetime(2026, 12, 5, tzinfo=UTC)


def _profile(**raw: object) -> Candidate:
    payload = ExtractedResume.model_validate(raw)
    return map_extracted_resume(payload)


def _ready() -> tuple[Candidate, IntakeReviewState]:
    synthetic = _profile(
        first_name="Mina",
        last_name="Example",
        professional_summary="Original summary",
        experience=[
            {
                "company": "Example Lab",
                "title": "Builder",
                "start": "2022",
                "normalized_title": "Engineer",
                "responsibilities": ["Build test systems"],
                "skills": [{"name": "Python"}],
            },
        ],
    )
    candidate = synthetic.model_copy(
        update={
            "intake_status": "in_review",
            "personal_info": PersonalInfo(
                first_name="Mina",
                last_name="Example",
                location=Location(country="Canada"),
                email="example@example.invalid",
                phone_number="555 010 1234",
                date_of_birth=date(1995, 4, 12),
            ),
        }
    )
    review = IntakeReviewState(base_revision=0, upfront_facts_reviewed=True)
    return candidate.confirm_ready(_NOW, review_state=build_review_readiness_snapshot(candidate, review)), review


def test_profile_values_are_derived_and_sensitive_model_errors_hide_input() -> None:
    facts = PersonalInfo(first_name="Mina", last_name="Example")
    candidate = Candidate(candidate_id="c", personal_info=facts)
    assert facts.effective_preferred_name == "Mina Example"
    assert facts.model_copy(update={"first_name": "Ari"}).effective_preferred_name == "Ari Example"
    assert candidate.evaluate_age_eligibility(18, _NOW.date()) is None
    assert "age" not in facts.model_dump()
    assert ApplicationProfile().availability == "immediate"
    assert ApplicationProfile(notice_period_days=10).availability == "notice_period"
    assert "availability" not in ApplicationProfile().model_dump()
    with pytest.raises(ValidationError) as caught:
        PersonalInfo.model_validate({"date_of_birth": "SYNTHETIC_PRIVATE"})
    assert "SYNTHETIC_PRIVATE" not in str(caught.value)
    with pytest.raises(ValidationError) as caught:
        WorkAuthorization.model_validate(
            {
                "source": "search_assumed",
                "country_code": "CA",
                "authorized": True,
                "confirmed_at": _NOW,
            }
        )
    assert "search_assumed" not in str(caught.value)
    with pytest.raises(CandidateInvariantError, match="invalid_iso_code"):
        WorkAuthorization(country_code="ZZ", authorized=True, confirmed_at=_NOW)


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


def test_confirmation_rejects_draft_and_unknown_experience_is_distinct_from_zero() -> None:
    draft = Candidate(candidate_id="c")
    with pytest.raises(CandidateNotReadyError):
        draft.confirm_ready(_NOW, review_state=build_review_readiness_snapshot(draft, None))
    assert draft.total_experience_years(_NOW.date()) is None
    assert (
        draft.model_copy(update={"confirmed_fields": frozenset({"employment"})}).total_experience_years(_NOW.date())
        == 0.0
    )


def test_merge_preserves_omitted_null_empty_and_confirmed_paths() -> None:
    current, review = _ready()
    position = current.employment[0].positions[0]
    same = merge_candidate(
        current,
        _profile(
            experience=[{"company": "Example Lab", "title": "Builder", "start": "2022", "normalized_title": None}],
            first_name=None,
        ),
        existing_review=review,
    )
    assert same.candidate.personal_info.first_name == "Mina"
    assert same.candidate.employment[0].positions[0] == position
    assert not any(gap.field_key == "personal_info.first_name" for gap in same.review.gaps)
    empty = merge_candidate(current, _profile(experience=[], skills=[]), existing_review=review)
    assert empty.candidate.employment == current.employment
    assert empty.candidate.skills == current.skills
    assert {"employment", "skills"} <= {gap.field_key for gap in empty.review.gaps}
    inserted = merge_candidate(current, _profile(projects=[{"name": "Synthetic Project"}]), existing_review=review)
    assert inserted.has_semantic_delta
    assert inserted.candidate.projects[0].project_id.startswith("proj-")


def test_conflict_and_ambiguity_roundtrip_then_resolve_into_same_entity() -> None:
    current, review = _ready()
    role_id = current.employment[0].positions[0].position_id
    proposed = _profile(
        professional_summary="Revised summary",
        experience=[
            {
                "company": "Example Lab",
                "title": "Builder",
                "start": "2022-04",
                "skills": [{"name": "SQLite"}],
                "responsibilities": ["Migrate synthetic data"],
            },
        ],
        projects=[
            {"name": "Sample", "position": {"company": "Example Lab", "title": "Builder", "start": "2022-04"}},
        ],
    )
    merged = merge_candidate(current, proposed, existing_review=review)
    assert merged.candidate.intake_status == "in_review"
    assert merged.candidate.professional_summary == "Original summary"
    stored = IntakeReviewState.model_validate_json(merged.review.model_dump_json(exclude_unset=True))
    assert len(stored.ambiguities) == len(stored.conflicts) == 1
    ambiguity, conflict = stored.ambiguities[0], stored.conflicts[0]
    assert isinstance(ambiguity.incoming_entity, Position)
    assert ambiguity.incoming_entity.model_fields_set == merged.review.ambiguities[0].incoming_entity.model_fields_set
    assert ambiguity.linked_skill_names == ("SQLite",)
    assert ambiguity.linked_project_ids == (merged.candidate.projects[0].project_id,)
    fixed, updated = apply_human_review_patch(
        Candidate.model_validate_json(merged.candidate.model_dump_json()),
        stored,
        ReviewPatchCommand(
            candidate_id=current.candidate_id,
            expected_revision=current.revision,
            conflict_resolutions=(ConflictResolution(conflict_id=conflict.conflict_id, action="accept_incoming"),),
            ambiguity_resolutions=(
                AmbiguityResolution(
                    ambiguity_id=ambiguity.ambiguity_id,
                    action="merge_into_existing",
                    target_entity_id=role_id,
                ),
            ),
        ),
        now=_NOW,
    )
    assert updated.ambiguities[0].resolution_status == "merged_into_existing"
    assert updated.conflicts[0].resolution_status == "accepted_incoming"
    assert fixed.professional_summary == "Revised summary"
    assert fixed.employment[0].positions[0].position_id == role_id
    assert fixed.projects[0].position_id == role_id
    assert {skill.name for skill in fixed.skills_for_position(role_id)} == {"Python", "SQLite"}


def test_clears_and_tombstones_survive_reimport_and_remove_associations() -> None:
    current, review = _ready()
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
        now=_NOW,
    )
    assert updated.intake_status == "in_review"
    assert not updated.skills[0].position_ids
    replay = merge_candidate(
        updated,
        _profile(
            professional_summary="Original summary",
            experience=[
                {"company": "Example Lab", "title": "Builder", "start": "2022", "skills": [{"name": "Python"}]}
            ],
        ),
        existing_review=review,
    )
    assert replay.candidate.professional_summary is None
    assert replay.candidate.employment[0].positions == []
    assert not replay.review.conflicts
    assert any(gap.blocking and gap.field_key == "personal_info.location.country" for gap in replay.review.gaps)


def test_merge_stabilizes_replay_preserves_resolution_and_keeps_same_key_entities_distinct() -> None:
    current, review = _ready()
    pos_id = current.employment[0].positions[0].position_id
    incoming = _profile(
        experience=[
            {"company": "Example Lab", "title": "Builder", "start": "2022-04", "location": "Remote"},
            {"company": "Example Lab", "title": "Builder", "start": "2022", "location": "Montreal"},
            {"company": "Example Lab", "title": "Builder", "start": "2022", "location": "Ottawa"},
        ],
    )
    first = merge_candidate(current, incoming, existing_review=review)
    assert len(first.review.ambiguities) == 2
    assert len(first.candidate.employment[0].positions) == 1

    replayed = merge_candidate(first.candidate, incoming, existing_review=first.review)
    assert replayed.review.ambiguities == first.review.ambiguities

    discarded_candidate, discarded_review = apply_human_review_patch(
        first.candidate,
        first.review,
        ReviewPatchCommand(
            candidate_id=current.candidate_id,
            expected_revision=current.revision,
            ambiguity_resolutions=tuple(
                AmbiguityResolution(ambiguity_id=amb.ambiguity_id, action="discard")
                for amb in first.review.ambiguities
            ),
        ),
        now=_NOW,
    )
    after_discard = merge_candidate(discarded_candidate, incoming, existing_review=discarded_review)
    assert all(amb.resolution_status == "discarded" for amb in after_discard.review.ambiguities)
    assert after_discard.candidate.employment[0].positions[0].position_id == pos_id

    fresh_same_key = merge_candidate(
        None,
        _profile(
            experience=[
                {"company": "Example Lab", "title": "Analyst", "start": "2021", "location": "A"},
                {"company": "Example Lab", "title": "Analyst", "start": "2021", "location": "B"},
            ],
        ),
    )
    assert [pos.location for pos in fresh_same_key.candidate.employment[0].positions] == ["A", "B"]


def test_human_upsert_validates_atomically_and_confirms_only_supplied_fields() -> None:
    current = _profile(
        first_name="Mina",
        last_name="Example",
        experience=[
            {
                "company": "Example Lab",
                "title": "Builder",
                "start": "2022",
                "end": "2024",
                "location": "Toronto",
            },
        ],
    )
    role = current.employment[0].positions[0]
    review = IntakeReviewState(base_revision=0, upfront_facts_reviewed=True)

    with pytest.raises(CandidateInvariantError, match="date_range:invalid_order"):
        apply_human_review_patch(
            current,
            review,
            ReviewPatchCommand(
                candidate_id=current.candidate_id,
                expected_revision=0,
                upsert_entities=(
                    UpsertEntity(
                        entity=Position(
                            position_id=role.position_id,
                            start=parse_partial_date("2026-01"),
                            end=parse_partial_date("2025-06"),
                            title="Lead Builder",
                        ),
                        parent_entity_id=current.employment[0].employment_id,
                    ),
                ),
            ),
            now=_NOW,
        )

    edited, _ = apply_human_review_patch(
        current,
        review,
        ReviewPatchCommand(
            candidate_id=current.candidate_id,
            expected_revision=0,
            upsert_entities=(
                UpsertEntity(
                    entity=Position(
                        position_id=role.position_id,
                        start=parse_partial_date("2025-01"),
                        end=parse_partial_date("2025-06"),
                        title="Lead Builder",
                    ),
                    parent_entity_id=current.employment[0].employment_id,
                ),
            ),
        ),
        now=_NOW,
    )
    updated_role = edited.employment[0].positions[0]
    assert (updated_role.title, updated_role.location) == ("Lead Builder", "Toronto")
    assert f"position:{role.position_id}.title" in edited.confirmed_fields
    assert f"position:{role.position_id}.start" in edited.confirmed_fields
    assert f"position:{role.position_id}.end" in edited.confirmed_fields
    assert f"position:{role.position_id}.location" not in edited.confirmed_fields


def test_project_ambiguity_resolved_before_position_binds_to_resolved_position() -> None:
    current = _profile(
        first_name="Mina",
        last_name="Example",
        experience=[{"company": "Example Lab", "title": "Builder", "start": "2022"}],
        projects=[{"name": "Sample", "start": "2022"}],
    )
    current = current.model_copy(
        update={
            "intake_status": "in_review",
            "personal_info": PersonalInfo(
                first_name="Mina", last_name="Example", location=Location(country="Canada"),
            ),
        }
    )
    review = IntakeReviewState(base_revision=0, upfront_facts_reviewed=True)
    current = current.confirm_ready(_NOW, review_state=build_review_readiness_snapshot(current, review))
    role_id = current.employment[0].positions[0].position_id
    proj_id = current.projects[0].project_id

    merged = merge_candidate(
        current,
        _profile(
            experience=[{"company": "Example Lab", "title": "Builder", "start": "2022-04"}],
            projects=[
                {
                    "name": "Sample",
                    "start": "2022-04",
                    "position": {"company": "Example Lab", "title": "Builder", "start": "2022-04"},
                },
            ],
        ),
        existing_review=review,
    )
    pos_amb = next(item for item in merged.review.ambiguities if item.entity_kind == "position")
    proj_amb = next(item for item in merged.review.ambiguities if item.entity_kind == "project")

    resolved, updated_review = apply_human_review_patch(
        merged.candidate,
        merged.review,
        ReviewPatchCommand(
            candidate_id=current.candidate_id,
            expected_revision=current.revision,
            ambiguity_resolutions=(
                AmbiguityResolution(
                    ambiguity_id=proj_amb.ambiguity_id,
                    action="merge_into_existing",
                    target_entity_id=proj_id,
                ),
                AmbiguityResolution(
                    ambiguity_id=pos_amb.ambiguity_id,
                    action="merge_into_existing",
                    target_entity_id=role_id,
                ),
            ),
        ),
        now=_NOW,
    )
    assert not any(item.resolution_status == "pending" for item in updated_review.ambiguities)
    assert not any(gap.blocking for gap in updated_review.gaps)
    assert resolved.projects[0].project_id == proj_id
    assert resolved.projects[0].position_id == role_id


def test_deleting_resolved_position_clears_pending_project_ambiguity_and_rejects_dangling_position() -> None:
    current, review = _ready()
    current = current.model_copy(
        update={"projects": [Project(project_id="proj-existing", name="Sample", start=parse_partial_date("2022"))]}
    )
    role_id = current.employment[0].positions[0].position_id
    merged = merge_candidate(
        current,
        _profile(
            experience=[{"company": "Example Lab", "title": "Builder", "start": "2022-04"}],
            projects=[
                {
                    "name": "Sample",
                    "start": "2022-04",
                    "position": {"company": "Example Lab", "title": "Builder", "start": "2022-04"},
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
        now=_NOW,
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
        now=_NOW,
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


def test_ambiguity_create_new_does_not_confirm_extracted_nulls_and_position_first_binds_project_merge() -> None:
    current, review = _ready()
    current = current.model_copy(
        update={"projects": [Project(project_id="proj-existing", name="Sample", start=parse_partial_date("2022"))]}
    )
    role_id = current.employment[0].positions[0].position_id
    proj_id = current.projects[0].project_id

    merged = merge_candidate(
        current,
        _profile(
            experience=[
                {
                    "company": "Example Lab",
                    "title": "Builder",
                    "start": "2022-04",
                    "normalized_title": None,
                },
            ],
            projects=[
                {
                    "name": "Sample",
                    "start": "2022-04",
                    "position": {"company": "Example Lab", "title": "Builder", "start": "2022-04"},
                },
            ],
        ),
        existing_review=review,
    )
    pos_amb = next(item for item in merged.review.ambiguities if item.entity_kind == "position")
    assert isinstance(pos_amb.incoming_entity, Position)
    assert "normalized_title" in pos_amb.incoming_entity.model_fields_set

    created, _ = apply_human_review_patch(
        merged.candidate,
        merged.review,
        ReviewPatchCommand(
            candidate_id=current.candidate_id,
            expected_revision=current.revision,
            ambiguity_resolutions=(AmbiguityResolution(ambiguity_id=pos_amb.ambiguity_id, action="create_new"),),
        ),
        now=_NOW,
    )
    new_pos_id = pos_amb.incoming_entity.position_id
    assert f"position:{new_pos_id}.normalized_title" not in created.confirmed_fields
    assert f"position:{new_pos_id}.normalized_title" not in created.cleared_fields

    proj_amb = next(item for item in merged.review.ambiguities if item.entity_kind == "project")
    resolved, updated_review = apply_human_review_patch(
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
                AmbiguityResolution(
                    ambiguity_id=proj_amb.ambiguity_id,
                    action="merge_into_existing",
                    target_entity_id=proj_id,
                ),
            ),
        ),
        now=_NOW,
    )
    assert not any(item.resolution_status == "pending" for item in updated_review.ambiguities)
    assert resolved.projects[0].project_id == proj_id
    assert resolved.projects[0].position_id == role_id
    assert f"project:{proj_id}.position_id" in resolved.confirmed_fields


def test_deleting_project_drops_dangling_linked_project_ids_on_remaining_ambiguities() -> None:
    current, review = _ready()
    role_id = current.employment[0].positions[0].position_id
    direct_proj = Project(project_id="proj-direct", name="Direct", start=parse_partial_date("2022"))
    amb_proj = Project(project_id="proj-existing", name="Sample", start=parse_partial_date("2022"))
    current = current.model_copy(update={"projects": [direct_proj, amb_proj]})

    merged = merge_candidate(
        current,
        _profile(
            experience=[{"company": "Example Lab", "title": "Builder", "start": "2022-04"}],
            projects=[
                {
                    "name": "Sample",
                    "start": "2022-04",
                    "position": {"company": "Example Lab", "title": "Builder", "start": "2022-04"},
                },
                {
                    "name": "Direct",
                    "start": "2022",
                    "position": {"company": "Example Lab", "title": "Builder", "start": "2022-04"},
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

    # Branch 1 & 3: delete pending Project ambiguity target + directly linked live project
    after_pending_delete, review_after_pending = apply_human_review_patch(
        merged.candidate,
        merged.review,
        ReviewPatchCommand(
            candidate_id=current.candidate_id,
            expected_revision=current.revision,
            delete_entity_ids=("proj-existing", "proj-direct"),
        ),
        now=_NOW,
    )
    pos_after = next(item for item in review_after_pending.ambiguities if item.entity_kind == "position")
    assert pos_after.linked_project_ids == ()
    validate_review_state(after_pending_delete, review_after_pending)

    # Branch 2: resolve Project ambiguity via merge_into_existing, then delete its resolved_target_id
    after_proj_merge, review_after_merge = apply_human_review_patch(
        merged.candidate,
        merged.review,
        ReviewPatchCommand(
            candidate_id=current.candidate_id,
            expected_revision=current.revision,
            ambiguity_resolutions=(
                AmbiguityResolution(
                    ambiguity_id=proj_amb.ambiguity_id,
                    action="merge_into_existing",
                    target_entity_id="proj-existing",
                ),
            ),
        ),
        now=_NOW,
    )
    after_resolved_delete, review_after_resolved_delete = apply_human_review_patch(
        after_proj_merge,
        review_after_merge,
        ReviewPatchCommand(
            candidate_id=current.candidate_id,
            expected_revision=current.revision,
            delete_entity_ids=("proj-existing", "proj-direct"),
        ),
        now=_NOW,
    )
    pos_after_resolved = next(
        item for item in review_after_resolved_delete.ambiguities if item.entity_kind == "position"
    )
    assert pos_after_resolved.linked_project_ids == ()
    validate_review_state(after_resolved_delete, review_after_resolved_delete)

    # Also verify resolved Position ambiguity retains no dangling incoming project ID on target delete
    resolved_pos_cand, resolved_pos_review = apply_human_review_patch(
        after_proj_merge,
        review_after_merge,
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
        now=_NOW,
    )
    after_both_delete, review_both_delete = apply_human_review_patch(
        resolved_pos_cand,
        resolved_pos_review,
        ReviewPatchCommand(
            candidate_id=current.candidate_id,
            expected_revision=current.revision,
            delete_entity_ids=("proj-existing", "proj-direct"),
        ),
        now=_NOW,
    )
    assert review_both_delete.ambiguities == (
        next(
            item.model_copy(update={"linked_project_ids": ()})
            for item in resolved_pos_review.ambiguities
            if item.entity_kind == "position"
        ),
    )
    validate_review_state(after_both_delete, review_both_delete)


def test_skill_ambiguity_remaps_prunes_merges_and_validates_live_references() -> None:
    current, review = _ready()
    role_id = current.employment[0].positions[0].position_id
    emp_id = current.employment[0].employment_id
    proj = Project(project_id="proj-live", name="Alpha", start=parse_partial_date("2022"))
    skill_a = CandidateSkill(
        candidate_skill_id="csk-a",
        name="Python",
        position_ids=[role_id],
        project_ids=["proj-live"],
    )
    skill_b = CandidateSkill(candidate_skill_id="csk-b", name="Python ")
    current = current.model_copy(update={"projects": [proj], "skills": [skill_a, skill_b]})

    # 1. Reconcile remaps incoming CandidateSkill.position_ids via reconciled_ids BEFORE creating ambiguity,
    #    preserving exclude_unset when project_ids is omitted.
    incoming = _profile(
        experience=[
            {"company": "Example Lab", "title": "Builder", "start": "2022", "skills": [{"name": "Python"}]},
        ],
    )
    merged = merge_candidate(current, incoming, existing_review=review)
    skill_amb = next(item for item in merged.review.ambiguities if item.entity_kind == "skill")
    assert isinstance(skill_amb.incoming_entity, CandidateSkill)
    assert skill_amb.incoming_entity.position_ids == [role_id]
    assert "project_ids" not in skill_amb.incoming_entity.model_fields_set
    validate_review_state(merged.candidate, merged.review)

    # 2. merge_into_existing preserves existing position_ids / project_ids (skips empty incoming, unions non-empty)
    skill_in_with_proj = _profile(
        experience=[{"company": "Example Lab", "title": "Builder", "start": "2022"}],
        projects=[{"name": "Alpha", "start": "2022", "skills": [{"name": "Python"}]}],
    )
    merged_single = merge_candidate(
        current.model_copy(
            update={"skills": [CandidateSkill(candidate_skill_id="csk-a", name="Python", position_ids=[role_id])]}
        ),
        _profile(experience=[{"company": "Example Lab", "title": "Builder", "start": "2022"}]),
        existing_review=review,
    )
    assert not any(gap.reason == "explicit_empty_kept_existing" for gap in merged_single.review.gaps)
    assert merged_single.candidate.skills[0].position_ids == [role_id]
    merged_with_proj = merge_candidate(merged_single.candidate, skill_in_with_proj, existing_review=review)
    assert merged_with_proj.candidate.skills[0].position_ids == [role_id]
    assert merged_with_proj.candidate.skills[0].project_ids == ["proj-live"]

    resolved_skill, review_after_merge = apply_human_review_patch(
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
        now=_NOW,
    )
    merged_skill = next(s for s in resolved_skill.skills if s.candidate_skill_id == "csk-a")
    assert merged_skill.position_ids == [role_id]
    assert merged_skill.project_ids == ["proj-live"]

    # Explicit human upsert (keep_unknown=False) can still clear/replace position_ids
    cleared_skill, _ = apply_human_review_patch(
        resolved_skill,
        review_after_merge,
        ReviewPatchCommand(
            candidate_id=current.candidate_id,
            expected_revision=current.revision,
            upsert_entities=(
                UpsertEntity(
                    entity=CandidateSkill(candidate_skill_id="csk-a", name="Python", position_ids=[]),
                    parent_entity_id=None,
                ),
            ),
        ),
        now=_NOW,
    )
    assert next(s for s in cleared_skill.skills if s.candidate_skill_id == "csk-a").position_ids == []

    # 3. _Editor.delete prunes removed_ids from pending CandidateSkill ambiguity (direct + cascading Employment)
    incoming_both = _profile(
        experience=[{"company": "Example Lab", "title": "Builder", "start": "2022", "skills": [{"name": "Python"}]}],
        projects=[{"name": "Alpha", "start": "2022", "skills": [{"name": "Python"}]}],
    )
    merged_both = merge_candidate(current, incoming_both, existing_review=review)
    after_emp_del, review_after_emp_del = apply_human_review_patch(
        merged_both.candidate,
        merged_both.review,
        ReviewPatchCommand(
            candidate_id=current.candidate_id,
            expected_revision=current.revision,
            delete_entity_ids=(emp_id, "proj-live"),
        ),
        now=_NOW,
    )
    pruned_amb = next(item for item in review_after_emp_del.ambiguities if item.entity_kind == "skill")
    assert isinstance(pruned_amb.incoming_entity, CandidateSkill)
    assert pruned_amb.incoming_entity.position_ids == []
    assert pruned_amb.incoming_entity.project_ids == []
    validate_review_state(after_emp_del, review_after_emp_del)

    # 4. validate_review_state rejects non-live or duplicate position_ids / project_ids on pending CandidateSkill
    for bad_skill in (
        CandidateSkill(candidate_skill_id="csk-bad-pos", name="Python", position_ids=["pos-missing"]),
        CandidateSkill(candidate_skill_id="csk-bad-proj", name="Python", project_ids=["proj-missing"]),
        CandidateSkill(candidate_skill_id="csk-dup", name="Python", position_ids=[role_id, role_id]),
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
