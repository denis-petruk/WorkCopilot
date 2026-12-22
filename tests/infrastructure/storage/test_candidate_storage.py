"""Synthetic on-disk SQLite, v1 upgrade and artifact tests with no inference or network."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pytest

from job_automation.candidate.domain.intake import IntakeReviewState, PendingArtifact, ReviewPatchCommand
from job_automation.candidate.domain.merge import apply_human_review_patch, build_review_readiness_snapshot
from job_automation.candidate.domain.migration import upgrade_persisted_candidate
from job_automation.candidate.domain.models import (
    Candidate,
    Employment,
    Location,
    MergeAmbiguity,
    MergeConflict,
    PersonalInfo,
    Position,
    Project,
)
from job_automation.infrastructure.storage.artifact_store import LocalFileArtifactStore
from job_automation.infrastructure.storage.candidate_repo import SQLiteCandidateRepository
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.shared.errors import (
    CandidateNotReadyError,
    PathTraversalError,
    PersistenceError,
    SchemaVersionMismatchError,
    SingleActiveCandidateError,
    StaleRevisionError,
)
from job_automation.skills.domain.models import CandidateSkill

_NOW = datetime(2026, 12, 5, tzinfo=UTC)
_RAW = b"Synthetic resume fixture"


def _path(store: LocalFileArtifactStore, rel_path: str) -> Path:
    return store._root / rel_path


def _artifact(*, created_at: datetime = _NOW) -> PendingArtifact:
    artifact_id = f"art-{uuid4().hex}"
    return PendingArtifact(
        artifact_id=artifact_id,
        rel_path=f"artifacts/master/{artifact_id}.txt",
        media_type="text/plain",
        original_filename=r"synthetic\directory/example.txt",
        sha256=sha256(_RAW).hexdigest(),
        byte_size=len(_RAW),
        created_at=created_at,
    )


def _draft() -> Candidate:
    return Candidate(
        candidate_id="candidate-fixture",
        personal_info=PersonalInfo(
            first_name="Mina", last_name="Example", location=Location(country="Canada"),
        ),
        employment=[
            Employment(
                employment_id="emp-fixture",
                company="Synthetic Studio",
                positions=[Position(position_id="pos-old", title="Builder", start_date="2023")],
            ),
        ],
    )


@pytest.fixture
def storage(tmp_path: Path) -> tuple[SQLiteDatabase, SQLiteCandidateRepository, LocalFileArtifactStore]:
    db = SQLiteDatabase(tmp_path / "application.db")
    assert db.apply_migrations() == (1, 2, 3, 4, 5, 6, 7, 8)
    return db, SQLiteCandidateRepository(db), LocalFileArtifactStore(tmp_path)


def test_migration_is_atomic_idempotent_and_configures_each_connection(tmp_path: Path) -> None:
    database = SQLiteDatabase(tmp_path / "application.db", busy_timeout_ms=4000)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(database.apply_migrations)
        second = pool.submit(database.apply_migrations)
        assert sorted((first.result(), second.result())) == [(), (1, 2, 3, 4, 5, 6, 7, 8)]
    with database.transaction(write=False) as connection:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert connection.execute("PRAGMA busy_timeout").fetchone()[0] == 4000
        assert connection.execute("SELECT count(*) FROM schema_migrations").fetchone()[0] == 8
        tables = {
            row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        assert {"candidates", "intake_reviews", "artifacts", "skills", "skill_relations"} <= tables
    assert database.path.stat().st_mode & 0o777 == 0o600


def test_cas_promotion_and_typed_review_survive_restart(
    storage: tuple[SQLiteDatabase, SQLiteCandidateRepository, LocalFileArtifactStore],
) -> None:
    db, repo, store = storage
    draft = repo.upsert_upfront_candidate(
        _draft(), IntakeReviewState(base_revision=0, upfront_facts_reviewed=True), expected_revision=None,
    )
    assert draft.revision == 1
    with pytest.raises(SingleActiveCandidateError):
        repo.upsert_upfront_candidate(
            Candidate(candidate_id="second"), IntakeReviewState(base_revision=0), expected_revision=None,
        )

    ambiguity = MergeAmbiguity(
        ambiguity_id="ambiguity-fixture",
        entity_kind="position",
        parent_entity_id="emp-fixture",
        candidate_entity_ids=["pos-old"],
        incoming_entity=Position(position_id="pos-new", title="Builder", start_date="2024"),
        linked_skill_names=("Python",),
    )
    conflict = MergeConflict(
        conflict_id="conflict-fixture",
        target_entity_id="pos-old",
        field_key="position:pos-old.start_date",
        value_type="string",
        existing_value="2023",
        incoming_value="2024",
    )
    review = IntakeReviewState(
        base_revision=1, upfront_facts_reviewed=True, ambiguities=(ambiguity,), conflicts=(conflict,),
    )
    artifact = _artifact()
    with store.import_lock() as acquired:
        assert acquired
        repo.reserve_pending_artifact(artifact)
        path = _path(store, artifact.rel_path)
        assert not path.exists()
        with db.transaction(write=False) as connection:
            reserved = connection.execute("SELECT status, original_filename FROM artifacts").fetchone()
            assert tuple(reserved) == ("pending_import", "example.txt")
        store.write_reserved_artifact(artifact, _RAW)
        candidate = repo.commit_intake_result(
            candidate=draft.model_copy(update={"intake_status": "in_review"}),
            review=review, promote_artifact_id=artifact.artifact_id, expected_revision=1, now=_NOW,
        )

    assert path.read_bytes() == _RAW
    assert path.stat().st_mode & 0o777 == 0o600
    assert candidate.revision == 2 and candidate.master_artifact_id == artifact.artifact_id
    restarted = SQLiteCandidateRepository(SQLiteDatabase(db.path))
    state = restarted.get_active_candidate()
    assert state is not None and state[0] == candidate and state[1] is not None
    assert state[1].base_revision == 2 and state[1].conflicts == (conflict,)
    loaded_entity = state[1].ambiguities[0].incoming_entity
    assert isinstance(loaded_entity, Position)
    assert loaded_entity.model_fields_set == ambiguity.incoming_entity.model_fields_set
    assert state[1].ambiguities == (ambiguity,)

    next_artifact = _artifact()
    with store.import_lock() as acquired:
        assert acquired
        repo.reserve_pending_artifact(next_artifact)
        store.write_reserved_artifact(next_artifact, _RAW)
        with pytest.raises(StaleRevisionError):
            restarted.commit_intake_result(
                candidate=draft, review=review, promote_artifact_id=next_artifact.artifact_id,
                expected_revision=1, now=_NOW,
            )
        with db.transaction() as connection:
            connection.execute(
                "CREATE TRIGGER reject_review BEFORE UPDATE ON intake_reviews "
                "BEGIN SELECT RAISE(ABORT, 'synthetic_failure'); END"
            )
        with pytest.raises(PersistenceError, match="transaction_failed"):
            restarted.commit_intake_result(
                candidate=state[0], review=state[1], promote_artifact_id=next_artifact.artifact_id,
                expected_revision=2, now=_NOW,
            )
        with db.transaction() as connection:
            artifacts = dict(connection.execute("SELECT artifact_id, status FROM artifacts").fetchall())
            connection.execute("DROP TRIGGER reject_review")
        assert artifacts == {artifact.artifact_id: "active", next_artifact.artifact_id: "pending_import"}
        assert restarted.get_active_candidate() == state
        changed = restarted.commit_intake_result(
            candidate=state[0], review=state[1], promote_artifact_id=next_artifact.artifact_id,
            expected_revision=2, now=_NOW,
        )
    assert changed.revision == 3 and changed.master_artifact_id == next_artifact.artifact_id
    with db.transaction(write=False) as connection:
        artifacts = dict(connection.execute("SELECT artifact_id, status FROM artifacts").fetchall())
    assert artifacts == {artifact.artifact_id: "superseded", next_artifact.artifact_id: "active"}


def test_ready_requires_import_and_confirmation_of_saved_review(
    storage: tuple[SQLiteDatabase, SQLiteCandidateRepository, LocalFileArtifactStore],
) -> None:
    _, repo, store = storage
    review = IntakeReviewState(base_revision=0, upfront_facts_reviewed=True)
    candidate = _draft().model_copy(update={"intake_status": "in_review"})
    ready = candidate.confirm_ready(_NOW, review_state=build_review_readiness_snapshot(candidate, review))
    with pytest.raises(CandidateNotReadyError):
        repo.upsert_upfront_candidate(ready, review, expected_revision=None)

    artifact = _artifact()
    with store.import_lock() as acquired:
        assert acquired
        repo.reserve_pending_artifact(artifact)
        store.write_reserved_artifact(artifact, _RAW)
        imported = repo.commit_intake_result(
            candidate=candidate, review=review, promote_artifact_id=artifact.artifact_id,
            expected_revision=None, now=_NOW,
        )
    stored_review = review.model_copy(update={"base_revision": 1})
    ready = imported.confirm_ready(_NOW, review_state=build_review_readiness_snapshot(imported, stored_review))
    with pytest.raises(CandidateNotReadyError):
        repo.upsert_upfront_candidate(ready, stored_review, expected_revision=1)
    with pytest.raises(CandidateNotReadyError):
        repo.save_review_update(
            candidate=ready.model_copy(update={"professional_summary": "unreviewed"}),
            review=stored_review, expected_revision=1,
        )
    saved = repo.save_review_update(candidate=ready, review=stored_review, expected_revision=1)
    assert saved.intake_status == "ready" and saved.revision == 2


def test_loads_and_upgrades_a_v1_record_with_legacy_gaps(tmp_path: Path) -> None:
    database = SQLiteDatabase(tmp_path / "application.db")
    database.apply_migrations()
    legacy = {
        "candidate_id": "cand-legacy",
        "personal_info": {
            "first_name": "Maya",
            "last_name": "Lin",
            "location": {
                "street_number": 42,
                "street_name": "Harbor Street",
                "apartment": "3B",
                "city": "Toronto",
                "province": "ON",
                "country": "Canada",
                "postal_code": "M5V 1A1",
            },
        },
        "application_profile": {
            "notice_period_days": 0,
            "available_from": {"kind": "year_month", "year": 2026, "month": 7, "day": None},
        },
        "links": [
            {
                "link_id": "lnk-1",
                "platform": "GitHub",
                "url": "https://forge.example.invalid/maya",
                "purpose": "Portfolio",
            }
        ],
        "employment": [
            {
                "employment_id": "emp-1",
                "company": "Harbor Tools",
                "positions": [
                    {
                        "position_id": "pos-1",
                        "title": "Developer",
                        "normalized_title": "Software Developer",
                        "specializations": ["Backend"],
                        "start": {"kind": "year_month", "year": 2024, "month": 2, "day": None},
                        "end": {"kind": "year_month", "year": 2024, "month": 5, "day": None},
                        "responsibilities": ["Maintained intake scripts."],
                        "achievements": [
                            {
                                "summary": "Cut review time in half.",
                                "outcomes": [
                                    {
                                        "numeric": 50,
                                        "change_type": "decrease",
                                        "skill": "Python",
                                        "evaluation_type": "%",
                                        "process": "weekly review time",
                                    }
                                ],
                            }
                        ],
                    }
                ],
            }
        ],
        "projects": [
            {
                "project_id": "proj-1",
                "name": "Verifier",
                "role": "Author",
                "project_type": "open_source",
                "start": {"kind": "unknown", "year": None, "month": None, "day": None},
                "end": {"kind": "unknown", "year": None, "month": None, "day": None},
                "position_id": "pos-1",
                "links": [],
                "responsibilities": [],
                "achievements": [],
            }
        ],
        "skills": [
            {
                "candidate_skill_id": "csk-1",
                "name": "Python",
                "category": "Languages",
                "years_of_experience": 2.0,
                "position_ids": ["pos-1"],
                "project_ids": ["proj-1"],
            }
        ],
        "education": [
            {
                "education_id": "edu-1",
                "school": "Harbor College",
                "level": "Diploma",
                "degree": "",
                "field_of_study": "Computing Systems",
                "start": {"kind": "unknown", "year": None, "month": None, "day": None},
                "end": {"kind": "year_month", "year": 2027, "month": 9, "day": None},
            }
        ],
        "credentials": [
            {
                "credential_id": "cred-1",
                "name": "Data Workshop",
                "date_achieved": {"kind": "year_month", "year": 2025, "month": 11, "day": None},
                "description": "Practised SQL joins.",
            }
        ],
        "interests": {"items": ["Automated testing"]},
        "confirmed_fields": [
            "interests.items",
            "position:pos-1.achievements",
            "position:pos-1.normalized_title",
            "position:pos-1.start",
            "skill:csk-1.years_of_experience",
            "personal_info.location.province",
            "personal_info.location.country",
        ],
        "cleared_fields": ["professional_summary"],
        "deleted_entity_keys": ["skill:legacy-tool"],
    }
    legacy_review = {
        "base_revision": 4,
        "upfront_facts_reviewed": True,
        "gaps": [],
        "ambiguities": [],
        "conflicts": [
            {
                "conflict_id": "conflict-ach-1",
                "target_entity_id": "pos-1",
                "field_key": "position:pos-1.achievements",
                "value_type": "achievements",
                "existing_value": [
                    {
                        "summary": "Cut review time in half.",
                        "outcomes": [
                            {
                                "numeric": 50,
                                "change_type": "decrease",
                                "skill": "Python",
                                "evaluation_type": "%",
                                "process": "weekly review time",
                            }
                        ],
                    }
                ],
                "incoming_value": [
                    {
                        "summary": "Cut review time from 4 hours to 2.",
                        "outcomes": [
                            {
                                "numeric": 2,
                                "change_type": "decrease",
                                "skill": "Python",
                                "evaluation_type": "hours",
                                "process": "weekly review time",
                            }
                        ],
                    }
                ],
                "resolution_status": "pending",
                "resolved_at": None,
            }
        ],
    }
    stamp = _NOW.isoformat()
    with database.transaction() as connection:
        connection.execute(
            "INSERT INTO candidates (schema_version, intake_status, master_artifact_id, payload_json, "
            "updated_at, confirmed_at, revision, candidate_id, created_at) "
            "VALUES (1, 'in_review', NULL, ?, ?, ?, 4, ?, ?)",
            (json.dumps(legacy), stamp, None, "cand-legacy", stamp),
        )
        connection.execute(
            "INSERT INTO intake_reviews (candidate_id, base_revision, artifact_id, upfront_facts_reviewed, "
            "gaps_json, ambiguities_json, conflicts_json, updated_at) VALUES (?, 4, NULL, 1, '[]', '[]', ?, ?)",
            ("cand-legacy", json.dumps(legacy_review["conflicts"]), stamp),
        )

    state = SQLiteCandidateRepository(database).get_active_candidate()
    assert state is not None and state[1] is not None
    candidate, review = state
    assert review is not None
    assert candidate.schema_version == 3
    position = candidate.employment[0].positions[0]
    assert (position.start_date, position.end_date, position.is_current) == ("2024-02", "2024-05", False)
    assert position.highlights == [
        "Maintained intake scripts.",
        "Cut review time in half. [outcome: decrease 50% in weekly review time using Python]",
    ]
    location = candidate.personal_info.location
    assert location is not None
    assert (location.street, location.unit, location.city, location.region) == (
        "42 Harbor Street",
        "3B",
        "Toronto",
        "ON",
    )
    assert location.postal_code == "M5V 1A1" and location.country == "Canada"
    assert candidate.application_profile.available_from == "2026-07"
    assert [link.type for link in candidate.links] == ["GitHub (Portfolio)"]
    project = candidate.projects[0]
    assert project.name == "Verifier" and project.highlights == []
    skill = candidate.skills[0]
    assert (skill.name, skill.source_category) == ("Python", "Languages")
    assert (skill.position_ids, skill.project_ids) == (["pos-1"], ["proj-1"])
    education = candidate.education[0]
    assert (education.institution, education.program, education.credential) == (
        "Harbor College",
        "Computing Systems",
        "Diploma",
    )
    assert (education.start_date, education.end_date, education.end_date_status) == (None, "2027-09", None)
    assert candidate.credentials[0].date == "2025-11"
    assert candidate.interests == ["Automated testing"]
    assert candidate.confirmed_fields == frozenset({
        "interests",
        "position:pos-1.highlights",
        "position:pos-1.start_date",
        "personal_info.location.region",
        "personal_info.location.country",
    })
    assert candidate.cleared_fields == frozenset({"professional_summary"})
    assert candidate.deleted_entity_keys == frozenset({"skill:legacy-tool"})
    gaps = {(gap.field_key, gap.reason, gap.detail) for gap in review.gaps}
    assert (
        "projects",
        "legacy_field_retired:project_dates_and_position_link",
        json.dumps({"proj-1": {"position_id": "pos-1"}}, sort_keys=True),
    ) in gaps
    retired_gap = next(
        gap for gap in review.gaps if gap.reason == "legacy_field_retired:project_dates_and_position_link"
    )
    assert retired_gap.blocking is False
    assert gaps - {(retired_gap.field_key, retired_gap.reason, retired_gap.detail)} == {
        ("position:pos-1.title", "legacy_field_retired:normalized_title", "Software Developer"),
        ("position:pos-1.title", "legacy_field_retired:specializations", "Backend"),
        (
            "position:pos-1.highlights",
            "legacy_field_retired:achievements.outcomes",
            "Structured Outcome metadata flattened to highlights and conflict string_list",
        ),
        ("project:proj-1.name", "legacy_field_retired:role,project_type", "role=Author; project_type=open_source"),
        ("skill:csk-1.name", "legacy_field_retired:years_of_experience", "2.0"),
        (
            "education:edu-1.credential",
            "legacy_field_retired:level",
            "Promoted v1 level 'Diploma' into credential because v1 degree was empty",
        ),
    }
    conflict = review.conflicts[0]
    assert conflict.field_key == "position:pos-1.highlights"
    assert conflict.value_type == "string_list"
    assert conflict.existing_value == position.highlights
    assert conflict.incoming_value == [
        "Maintained intake scripts.",
        "Cut review time from 4 hours to 2. [outcome: decrease 2 hours in weekly review time using Python]",
    ]
    assert review.base_revision == 4 and review.upfront_facts_reviewed is True


def test_rejects_future_candidate_schema_and_invalid_review_payload(
    storage: tuple[SQLiteDatabase, SQLiteCandidateRepository, LocalFileArtifactStore],
) -> None:
    db, repo, _ = storage
    repo.upsert_upfront_candidate(_draft(), IntakeReviewState(base_revision=0), expected_revision=None)
    with db.transaction() as connection:
        connection.execute("UPDATE intake_reviews SET ambiguities_json = ?", ('["SYNTHETIC_INVALID"]',))
    with pytest.raises(PersistenceError, match="invalid_persisted_review") as invalid:
        repo.get_active_candidate()
    assert "SYNTHETIC_INVALID" not in str(invalid.value)
    with db.transaction(write=False) as connection:
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(candidates)")}
        assert not {"first_name", "last_name", "country"} & columns
    with db.transaction() as connection:
        connection.execute("UPDATE intake_reviews SET ambiguities_json = '[]'")
        connection.execute(
            "UPDATE intake_reviews SET conflicts_json = ?",
            (
                '[{"conflict_id":"c1","target_entity_id":"pos-missing",'
                '"field_key":"position:pos-missing.title","value_type":"string",'
                '"existing_value":"A","incoming_value":"B"}]',
            ),
        )
    with pytest.raises(PersistenceError, match="invalid_persisted_payload"):
        repo.get_active_candidate()
    with db.transaction() as connection:
        connection.execute("UPDATE candidates SET schema_version = ?", (4,))
    with pytest.raises(SchemaVersionMismatchError):
        repo.get_active_candidate()


def test_store_rejects_ancestor_swap_after_initialization(tmp_path: Path) -> None:
    parent = tmp_path / "parent"
    root = parent / "root"
    store = LocalFileArtifactStore(root)
    swapped = tmp_path / "swapped"
    (swapped / "root" / "artifacts" / "master").mkdir(parents=True, mode=0o700)
    backup = tmp_path / "backup"
    parent.rename(backup)
    parent.symlink_to(swapped, target_is_directory=True)
    with pytest.raises(PathTraversalError):
        with store.import_lock():
            pass

    parent.unlink()
    swapped.rename(parent)
    with pytest.raises(PathTraversalError):
        with store.import_lock():
            pass


def test_cleanup_skips_live_import_and_recovers_dead_pending_and_temporary_files(
    tmp_path: Path,
    storage: tuple[SQLiteDatabase, SQLiteCandidateRepository, LocalFileArtifactStore],
) -> None:
    db, repo, store = storage
    stale = _artifact(created_at=_NOW - timedelta(hours=2))
    row_only = _artifact(created_at=_NOW - timedelta(hours=2))
    fresh = _artifact()
    temp_orphan = _path(store, _artifact().rel_path).with_suffix(".txt.tmp")
    temp_orphan.touch(mode=0o600)
    later = max(_NOW, datetime.fromtimestamp(temp_orphan.stat().st_mtime, UTC) + timedelta(hours=2))
    contender = LocalFileArtifactStore(tmp_path)
    with store.import_lock() as acquired:
        assert acquired
        repo.reserve_pending_artifact(stale)
        store.write_reserved_artifact(stale, _RAW)
        repo.reserve_pending_artifact(row_only)
        repo.reserve_pending_artifact(replace(fresh, created_at=later))
        assert repo.reconcile_orphan_artifacts(contender, now=later) == 0
        assert _path(store, stale.rel_path).is_file()
        assert temp_orphan.is_file()
    assert repo.reconcile_orphan_artifacts(contender, now=later) == 3
    assert not _path(store, stale.rel_path).exists()
    assert not temp_orphan.exists()
    with db.transaction(write=False) as connection:
        assert [row[0] for row in connection.execute("SELECT artifact_id FROM artifacts")] == [fresh.artifact_id]
    assert len(list((tmp_path / "artifacts").glob("*.lock"))) == 1
    assert repo.reconcile_orphan_artifacts(contender, now=later) == 0


def test_artifact_paths_and_bytes_are_validated(
    storage: tuple[SQLiteDatabase, SQLiteCandidateRepository, LocalFileArtifactStore],
) -> None:
    _, _, store = storage
    pending = _artifact()
    target = _path(store, pending.rel_path)
    for unsafe in ("../escape.pdf", "/etc/passwd", pending.rel_path.replace("master", "../master")):
        with pytest.raises(PathTraversalError):
            store.write_reserved_artifact(replace(pending, rel_path=unsafe), _RAW)
        with pytest.raises(PathTraversalError):
            store.delete_staged_or_orphan(pending.artifact_id, unsafe)
    target.symlink_to(target.with_name("outside.txt"))
    with pytest.raises(PersistenceError):
        store.write_reserved_artifact(pending, _RAW)
    target.unlink()
    with pytest.raises(PersistenceError, match="reservation_mismatch"):
        store.write_reserved_artifact(pending, b"invalid bytes")
    assert not target.exists()


def test_deleting_position_target_reloads_cleanly_from_sqlite(
    storage: tuple[SQLiteDatabase, SQLiteCandidateRepository, LocalFileArtifactStore],
) -> None:
    db, repo, store = storage
    draft = repo.upsert_upfront_candidate(
        _draft(), IntakeReviewState(base_revision=0, upfront_facts_reviewed=True), expected_revision=None,
    )
    resolved_ambiguity = MergeAmbiguity(
        ambiguity_id="ambiguity-merged",
        entity_kind="position",
        parent_entity_id="emp-fixture",
        candidate_entity_ids=["pos-old"],
        incoming_entity=Position(position_id="pos-new", title="Builder", start_date="2024"),
        resolution_status="merged_into_existing",
        resolved_target_id="pos-old",
        resolved_at=_NOW,
    )
    artifact = _artifact()
    with store.import_lock() as acquired:
        assert acquired
        repo.reserve_pending_artifact(artifact)
        store.write_reserved_artifact(artifact, _RAW)
        imported = repo.commit_intake_result(
            candidate=draft.model_copy(update={"intake_status": "in_review"}),
            review=IntakeReviewState(base_revision=1, upfront_facts_reviewed=True, ambiguities=(resolved_ambiguity,)),
            promote_artifact_id=artifact.artifact_id,
            expected_revision=1,
            now=_NOW,
        )

    restarted = SQLiteCandidateRepository(SQLiteDatabase(db.path))
    state = restarted.get_active_candidate()
    assert state is not None and state[1] is not None
    updated, updated_review = apply_human_review_patch(
        state[0],
        state[1].model_copy(update={"base_revision": imported.revision}),
        ReviewPatchCommand(
            candidate_id=imported.candidate_id,
            expected_revision=imported.revision,
            delete_entity_ids=("pos-old",),
        ),
        now=_NOW,
    )
    restarted.save_review_update(candidate=updated, review=updated_review, expected_revision=imported.revision)

    reloaded = SQLiteCandidateRepository(SQLiteDatabase(db.path)).get_active_candidate()
    assert reloaded is not None and reloaded[1] is not None
    assert reloaded[0].employment[0].positions == []
    assert reloaded[1].ambiguities == ()


def test_database_rejects_unsafe_sidecar(tmp_path: Path) -> None:
    db = SQLiteDatabase(tmp_path / "application.db")
    target = tmp_path / "synthetic-target"
    target.write_bytes(b"untouched")
    sidecar = tmp_path / "application.db-wal"
    sidecar.symlink_to(target)
    with pytest.raises(PathTraversalError):
        db.apply_migrations()
    assert target.read_bytes() == b"untouched"


def test_deleting_project_unlinks_pending_ambiguities_from_sqlite(
    storage: tuple[SQLiteDatabase, SQLiteCandidateRepository, LocalFileArtifactStore],
) -> None:
    db, repo, store = storage
    draft = _draft()
    draft = draft.model_copy(
        update={
            "projects": [
                Project(project_id="proj-old", name="Sample"),
                Project(project_id="proj-new", name="Sample"),
            ],
            "skills": [
                CandidateSkill(
                    candidate_skill_id="csk-1",
                    name="Python",
                    position_ids=["pos-old"],
                    project_ids=["proj-old"],
                ),
                CandidateSkill(candidate_skill_id="csk-2", name="Python"),
            ],
        }
    )
    draft = repo.upsert_upfront_candidate(
        draft, IntakeReviewState(base_revision=0, upfront_facts_reviewed=True), expected_revision=None,
    )
    pos_ambiguity = MergeAmbiguity(
        ambiguity_id="amb-pos",
        entity_kind="position",
        parent_entity_id="emp-fixture",
        candidate_entity_ids=["pos-old"],
        incoming_entity=Position(position_id="pos-new", title="Builder", start_date="2024"),
        linked_project_ids=("proj-new",),
    )
    project_ambiguity = MergeAmbiguity(
        ambiguity_id="amb-proj",
        entity_kind="project",
        candidate_entity_ids=["proj-old"],
        incoming_entity=Project(project_id="proj-new", name="Sample"),
    )
    skill_ambiguity = MergeAmbiguity(
        ambiguity_id="amb-skill",
        entity_kind="skill",
        candidate_entity_ids=["csk-1", "csk-2"],
        incoming_entity=CandidateSkill(
            candidate_skill_id="csk-new",
            name="Python",
            position_ids=["pos-old"],
            project_ids=["proj-old"],
        ),
    )
    artifact = _artifact()
    with store.import_lock() as acquired:
        assert acquired
        repo.reserve_pending_artifact(artifact)
        store.write_reserved_artifact(artifact, _RAW)
        imported = repo.commit_intake_result(
            candidate=draft.model_copy(update={"intake_status": "in_review"}),
            review=IntakeReviewState(
                base_revision=1,
                upfront_facts_reviewed=True,
                ambiguities=(pos_ambiguity, project_ambiguity, skill_ambiguity),
            ),
            promote_artifact_id=artifact.artifact_id,
            expected_revision=1,
            now=_NOW,
        )

    restarted = SQLiteCandidateRepository(SQLiteDatabase(db.path))
    state = restarted.get_active_candidate()
    assert state is not None and state[1] is not None
    updated, updated_review = apply_human_review_patch(
        state[0],
        state[1].model_copy(update={"base_revision": imported.revision}),
        ReviewPatchCommand(
            candidate_id=imported.candidate_id,
            expected_revision=imported.revision,
            delete_entity_ids=("proj-old",),
        ),
        now=_NOW,
    )
    restarted.save_review_update(candidate=updated, review=updated_review, expected_revision=imported.revision)

    reloaded = SQLiteCandidateRepository(SQLiteDatabase(db.path)).get_active_candidate()
    assert reloaded is not None and reloaded[1] is not None
    positions = [item for item in reloaded[1].ambiguities if item.entity_kind == "position"]
    skills = [item for item in reloaded[1].ambiguities if item.entity_kind == "skill"]
    assert positions[0].linked_project_ids == ()
    assert isinstance(skills[0].incoming_entity, CandidateSkill)
    assert skills[0].incoming_entity.position_ids == ["pos-old"]
    assert skills[0].incoming_entity.project_ids == []


def test_upfront_candidate_location_round_trips_on_disk(
    storage: tuple[SQLiteDatabase, SQLiteCandidateRepository, LocalFileArtifactStore],
) -> None:
    db, repo, _ = storage
    candidate = _draft().model_copy(
        update={
            "personal_info": PersonalInfo(
                first_name="Mina",
                last_name="Example",
                email="mina@example.invalid",
                location=Location(street="42 Harbor Street", unit="3B", city="Toronto", region="ON", country="Canada"),
            )
        }
    )
    repo.upsert_upfront_candidate(candidate, IntakeReviewState(base_revision=0), expected_revision=None)
    state = SQLiteCandidateRepository(SQLiteDatabase(db.path)).get_active_candidate()
    assert state is not None
    location = state[0].personal_info.location
    assert location is not None
    assert (location.street, location.unit, location.city, location.region, location.country) == (
        "42 Harbor Street",
        "3B",
        "Toronto",
        "ON",
        "Canada",
    )
    assert state[0].personal_info.email == "mina@example.invalid"


def test_v1_outcome_float_renders_like_the_design_example() -> None:
    candidate, review = upgrade_persisted_candidate(
        1,
        {
            "candidate_id": "cand-float",
            "personal_info": {"first_name": "Maya", "last_name": "Lin", "location": {"country": "Canada"}},
            "employment": [
                {
                    "employment_id": "emp-1",
                    "company": "Harbor Tools",
                    "positions": [
                        {
                            "position_id": "pos-1",
                            "title": "Developer",
                            "start": {"kind": "year_month", "year": 2024, "month": 2},
                            "end": {"kind": "year_month", "year": 2024, "month": 5},
                            "achievements": [
                                {
                                    "summary": "Cut review time in half.",
                                    "outcomes": [
                                        {
                                            "numeric": 50.0,
                                            "change_type": "decrease",
                                            "skill": "Python",
                                            "evaluation_type": "%",
                                            "process": "weekly review time",
                                        }
                                    ],
                                }
                            ],
                        }
                    ],
                }
            ],
        },
        None,
    )
    assert review is None
    assert candidate.schema_version == 3
    assert candidate.employment[0].positions[0].highlights == [
        "Cut review time in half. [outcome: decrease 50% in weekly review time using Python]"
    ]


def test_v2_record_upgrades_to_v3_and_preserves_ready_confirmability(tmp_path: Path) -> None:
    database = SQLiteDatabase(tmp_path / "application.db")
    database.apply_migrations()
    v2_payload = {
        "candidate_id": "cand-v2",
        "personal_info": {
            "first_name": "Maya",
            "last_name": "Lin",
            "location": {"country": "Canada"},
        },
        "employment": [
            {
                "employment_id": "emp-1",
                "company": "Harbor Tools",
                "positions": [
                    {
                        "position_id": "pos-1",
                        "title": "Dev",
                        "location": "Remote (Canada)",
                        "start_date": "2024-01",
                        "end_date": "2024-06",
                        "is_current": False,
                    },
                    {
                        "position_id": "pos-2",
                        "title": "Lead",
                        "location": "EMEA",
                        "start_date": "2024-07",
                        "is_current": True,
                    },
                ],
            }
        ],
        "projects": [
            {
                "project_id": "proj-1",
                "name": "Verifier",
                "start_date": "2024-02",
                "end_date": "2024-05",
                "is_current": False,
                "position_id": "pos-1",
            }
        ],
        "confirmed_fields": [
            "personal_info.first_name",
            "project:proj-1.start_date",
            "position:pos-1.location",
        ],
        "cleared_fields": ["project:proj-1.end_date"],
        "deleted_entity_keys": ["project:old proj::2023"],
    }
    stamp = _NOW.isoformat()
    with database.transaction() as connection:
        connection.execute(
            "INSERT INTO candidates (schema_version, intake_status, master_artifact_id, payload_json, "
            "updated_at, confirmed_at, revision, candidate_id, created_at) "
            "VALUES (2, 'ready', NULL, ?, ?, ?, 2, ?, ?)",
            (json.dumps(v2_payload), stamp, stamp, "cand-v2", stamp),
        )
        connection.execute(
            "INSERT INTO intake_reviews (candidate_id, base_revision, artifact_id, upfront_facts_reviewed, "
            "gaps_json, ambiguities_json, conflicts_json, updated_at) VALUES (?, 2, NULL, 1, ?, '[]', '[]', ?)",
            (
                "cand-v2",
                json.dumps(
                    [
                        {
                            "gap_id": "gap-proj-date",
                            "field_key": "project:proj-1.start_date",
                            "reason": "date_precision_unknown",
                            "blocking": False,
                        }
                    ]
                ),
                stamp,
            ),
        )
    state = SQLiteCandidateRepository(database).get_active_candidate()
    assert state is not None and state[1] is not None
    candidate, review = state
    assert review is not None
    assert candidate.schema_version == 3
    assert candidate.employment[0].positions[0].location == "remote"
    assert candidate.employment[0].positions[1].location is None
    assert "project:proj-1.start_date" not in candidate.confirmed_fields
    assert "position:pos-1.location" in candidate.confirmed_fields
    assert "project:proj-1.end_date" not in candidate.cleared_fields
    assert candidate.deleted_entity_keys == frozenset({"project:old proj"})
    assert not any(
        gap.field_key.startswith("project:") and gap.reason == "date_precision_unknown"
        for gap in review.gaps
    )
    assert any(
        gap.field_key == "projects"
        and gap.reason == "legacy_field_retired:project_dates_and_position_link"
        and not gap.blocking
        for gap in review.gaps
    )
    assert any(
        gap.field_key == "position:pos-2.location" and gap.reason == "location_unparsed" and not gap.blocking
        for gap in review.gaps
    )
    confirmed = candidate.confirm_ready(_NOW, review_state=build_review_readiness_snapshot(candidate, review))
    assert confirmed.intake_status == "ready"


def test_v2_pending_position_ambiguity_unparsed_location_remains_readable() -> None:
    from job_automation.candidate.domain.merge import validate_review_state

    payload = _draft().model_dump(mode="json")
    payload["schema_version"] = 2
    incoming = Position(position_id="pos-incoming", title="Builder", start_date="2024").model_dump(mode="json")
    incoming["location"] = "EMEA"
    review_payload = {
        "base_revision": 0,
        "ambiguities": [{
            "ambiguity_id": "amb-incoming",
            "entity_kind": "position",
            "parent_entity_id": "emp-fixture",
            "candidate_entity_ids": ["pos-old"],
            "incoming_entity": incoming,
        }],
    }
    candidate, review = upgrade_persisted_candidate(2, payload, review_payload)
    assert review is not None
    validate_review_state(candidate, review)
    assert any(g.field_key == "employment" and g.reason == "location_unparsed" and not g.blocking
               for g in review.gaps)


def test_v2_multiple_ambiguity_locations_preserve_each_gap() -> None:
    payload = _draft().model_dump(mode="json")
    payload["schema_version"] = 2
    ambiguities = []
    for index, location in enumerate(("EMEA", "APAC")):
        incoming = Position(position_id=f"pos-{index}", title="Builder", start_date="2024").model_dump(mode="json")
        incoming["location"] = location
        ambiguities.append({"ambiguity_id": f"amb-{index}", "entity_kind": "position",
                            "parent_entity_id": "emp-fixture", "candidate_entity_ids": ["pos-old"],
                            "incoming_entity": incoming})
    _, review = upgrade_persisted_candidate(2, payload, {"base_revision": 0, "ambiguities": ambiguities})
    assert review is not None
    gaps = [gap for gap in review.gaps if gap.field_key == "employment" and gap.reason == "location_unparsed"]
    assert {gap.detail for gap in gaps} == {"EMEA", "APAC"}
    assert len({gap.gap_id for gap in gaps}) == 2


def test_v2_position_location_conflict_preserves_each_unparsed_value() -> None:
    payload = _draft().model_dump(mode="json")
    payload["schema_version"] = 2
    payload["employment"] = [{"employment_id": "emp-1", "company": "Example", "positions": [
        {"position_id": "pos-1", "title": "Builder", "start_date": "2024", "location": "LATAM"}
    ]}]
    review_payload = {"base_revision": 0, "conflicts": [{
        "conflict_id": "conflict-1", "target_entity_id": "pos-1",
        "field_key": "position:pos-1.location", "value_type": "string",
        "existing_value": "EMEA", "incoming_value": "APAC",
    }]}
    _, review = upgrade_persisted_candidate(2, payload, review_payload)
    assert review is not None
    gaps = [gap for gap in review.gaps if gap.field_key == "position:pos-1.location"
            and gap.reason == "location_unparsed"]
    assert {gap.detail for gap in gaps} == {"LATAM", "EMEA", "APAC"}
    assert len({gap.gap_id for gap in gaps}) == 3


def test_v2_project_tombstone_preserves_delimiters_in_name() -> None:
    payload = _draft().model_dump(mode="json")
    payload["schema_version"] = 2
    payload["deleted_entity_keys"] = ["project:tools::parser::2022", "project:tools::2023"]
    candidate, _ = upgrade_persisted_candidate(2, payload, None)
    assert candidate.deleted_entity_keys == frozenset({"project:tools::parser", "project:tools"})


def test_profile_writer_saves_pronouns_once_and_reloads(
    storage: tuple[SQLiteDatabase, SQLiteCandidateRepository, LocalFileArtifactStore],
) -> None:
    # S34-04 happy path: the first save persists, a repeat save is a no-op, and a reload sees the value.
    from job_automation.infrastructure.storage.candidate_repo import CandidateProfileWriter

    db, repo, _ = storage
    repo.upsert_upfront_candidate(
        _draft(), IntakeReviewState(base_revision=0, upfront_facts_reviewed=True), expected_revision=None,
    )
    writer = CandidateProfileWriter(repo)
    writer.save_pronouns("she/her")
    writer.save_pronouns("they/them")
    reloaded = SQLiteCandidateRepository(SQLiteDatabase(db.path)).get_active_candidate()
    assert reloaded is not None and reloaded[0].application_profile.pronouns == "she/her"


def test_profile_writer_never_overwrites_existing_pronouns(
    storage: tuple[SQLiteDatabase, SQLiteCandidateRepository, LocalFileArtifactStore],
) -> None:
    # S34-04: a value already on the profile is never replaced, even by a fresh writer instance.
    from job_automation.infrastructure.storage.candidate_repo import CandidateProfileWriter

    db, repo, _ = storage
    repo.upsert_upfront_candidate(
        _draft(), IntakeReviewState(base_revision=0, upfront_facts_reviewed=True), expected_revision=None,
    )
    CandidateProfileWriter(repo).save_pronouns("he/him")
    CandidateProfileWriter(SQLiteCandidateRepository(SQLiteDatabase(db.path))).save_pronouns("they/them")
    reloaded = SQLiteCandidateRepository(SQLiteDatabase(db.path)).get_active_candidate()
    assert reloaded is not None and reloaded[0].application_profile.pronouns == "he/him"


def test_profile_writer_without_profile_raises_profile_write_error(
    storage: tuple[SQLiteDatabase, SQLiteCandidateRepository, LocalFileArtifactStore],
) -> None:
    # S34-04 failure path: no active candidate means nothing to write to; the error is the port's error type.
    from job_automation.forms.ports import ProfileWriteError
    from job_automation.infrastructure.storage.candidate_repo import CandidateProfileWriter

    _, repo, _ = storage
    with pytest.raises(ProfileWriteError):
        CandidateProfileWriter(repo).save_pronouns("she/her")
