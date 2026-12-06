"""Synthetic on-disk SQLite and artifact tests with no inference or network."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pytest

from job_automation.candidate.dates import parse_partial_date
from job_automation.candidate.intake_contracts import IntakeReviewState, PendingArtifact, ReviewPatchCommand
from job_automation.candidate.merge import apply_human_review_patch, build_review_readiness_snapshot
from job_automation.candidate.models import (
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
from job_automation.skills.models import CandidateSkill

_NOW = datetime(2026, 12, 5, tzinfo=UTC)
_RAW = b"Synthetic resume fixture"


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


@pytest.fixture
def storage(tmp_path: Path) -> tuple[SQLiteDatabase, SQLiteCandidateRepository, LocalFileArtifactStore]:
    db = SQLiteDatabase(tmp_path / "application.db")
    assert db.apply_migrations() == (1,)
    return db, SQLiteCandidateRepository(db), LocalFileArtifactStore(tmp_path)


def test_migration_is_atomic_idempotent_and_configures_each_connection(tmp_path: Path) -> None:
    database = SQLiteDatabase(tmp_path / "application.db", busy_timeout_ms=4000)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(database.apply_migrations)
        second = pool.submit(database.apply_migrations)
        assert sorted((first.result(), second.result())) == [(), (1,)]
    with database.transaction(write=False) as connection:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert connection.execute("PRAGMA busy_timeout").fetchone()[0] == 4000
        assert connection.execute("SELECT count(*) FROM schema_migrations").fetchone()[0] == 1
    assert database.path.stat().st_mode & 0o777 == 0o600


def test_cas_promotion_and_typed_review_survive_restart(
    storage: tuple[SQLiteDatabase, SQLiteCandidateRepository, LocalFileArtifactStore],
) -> None:
    db, repo, store = storage
    draft = Candidate(
        candidate_id="candidate-fixture",
        personal_info=PersonalInfo(
            first_name="Mina", last_name="Example", date_of_birth=date(1995, 4, 12),
            location=Location(country="Canada"),
        ),
        employment=[
            Employment(
                employment_id="emp-fixture",
                company="Synthetic Studio",
                positions=[
                    Position(
                        position_id="pos-old",
                        title="Builder",
                        start=parse_partial_date("2023"),
                    ),
                ],
            ),
        ],
    )
    draft = repo.upsert_upfront_candidate(
        draft, IntakeReviewState(base_revision=0, upfront_facts_reviewed=True), expected_revision=None,
    )
    assert draft.revision == 1
    with pytest.raises(SingleActiveCandidateError):
        repo.upsert_upfront_candidate(
            Candidate(candidate_id="second"), IntakeReviewState(base_revision=0), expected_revision=None
        )

    ambiguity = MergeAmbiguity(
        ambiguity_id="ambiguity-fixture",
        entity_kind="position",
        parent_entity_id="emp-fixture",
        candidate_entity_ids=["pos-old"],
        incoming_entity=Position(
            position_id="pos-new", title="Builder", normalized_title=None, start=parse_partial_date("2024"),
        ),
        linked_skill_names=("Python",),
    )
    conflict = MergeConflict(
        conflict_id="conflict-fixture",
        target_entity_id="pos-old",
        field_key="position:pos-old.start",
        value_type="partial_date",
        existing_value=parse_partial_date("2023"),
        incoming_value=parse_partial_date("2024"),
    )
    review = IntakeReviewState(
        base_revision=1, upfront_facts_reviewed=True, ambiguities=(ambiguity,), conflicts=(conflict,),
    )
    artifact = _artifact()
    with store.import_lock() as acquired:
        assert acquired
        repo.reserve_pending_artifact(artifact)
        path = store.resolve_path(artifact.rel_path)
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
    candidate = Candidate(
        candidate_id="candidate-fixture",
        intake_status="in_review",
        personal_info=PersonalInfo(first_name="Mina", last_name="Example", location=Location(country="Canada")),
    )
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


def test_rejects_future_candidate_schema_and_invalid_review_payload(
    storage: tuple[SQLiteDatabase, SQLiteCandidateRepository, LocalFileArtifactStore],
) -> None:
    db, repo, _ = storage
    candidate = Candidate(candidate_id="candidate-fixture")
    repo.upsert_upfront_candidate(candidate, IntakeReviewState(base_revision=0), expected_revision=None)
    with db.transaction() as connection:
        connection.execute("UPDATE intake_reviews SET ambiguities_json = ?", ('["SYNTHETIC_INVALID"]',))
    with pytest.raises(PersistenceError, match="invalid_persisted_review") as invalid:
        repo.get_active_candidate()
    assert "SYNTHETIC_INVALID" not in str(invalid.value)
    with db.transaction(write=False) as connection:
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(candidates)")}
        assert not {"first_name", "last_name", "country"} & columns
    with db.transaction() as connection:
        connection.execute(
            "UPDATE intake_reviews SET conflicts_json = ?",
            (
                '[{"conflict_id":"c1","target_entity_id":"pos-missing",'
                '"field_key":"position:pos-missing.title","value_type":"string",'
                '"existing_value":"A","incoming_value":"B"}]',
            ),
        )
    with pytest.raises(PersistenceError, match="invalid_persisted_review"):
        repo.get_active_candidate()
    with db.transaction() as connection:
        connection.execute("UPDATE candidates SET schema_version = ?", (2,))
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
    pending = _artifact()
    with pytest.raises(PathTraversalError):
        with store.import_lock():
            pass
    with pytest.raises(PathTraversalError):
        store.resolve_path(pending.rel_path)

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
    temp_orphan = store.resolve_path(_artifact().rel_path).with_suffix(".txt.tmp")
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
        assert store.resolve_path(stale.rel_path).is_file()
        assert temp_orphan.is_file()
    assert repo.reconcile_orphan_artifacts(contender, now=later) == 3
    assert not store.resolve_path(stale.rel_path).exists()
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
    target = store.resolve_path(pending.rel_path)
    for unsafe in ("../escape.pdf", "/etc/passwd", pending.rel_path.replace("master", "../master")):
        with pytest.raises(PathTraversalError):
            store.resolve_path(unsafe)
    target.symlink_to(target.with_name("outside.txt"))
    with pytest.raises(PathTraversalError):
        store.resolve_path(pending.rel_path)
    target.unlink()
    with pytest.raises(PersistenceError, match="reservation_mismatch"):
        store.write_reserved_artifact(pending, b"invalid bytes")
    assert not target.exists()


def test_deleting_merged_ambiguity_target_reloads_cleanly_from_sqlite(
    storage: tuple[SQLiteDatabase, SQLiteCandidateRepository, LocalFileArtifactStore],
) -> None:
    db, repo, store = storage
    draft = Candidate(
        candidate_id="candidate-fixture",
        personal_info=PersonalInfo(first_name="Mina", last_name="Example", location=Location(country="Canada")),
        employment=[
            Employment(
                employment_id="emp-fixture",
                company="Synthetic Studio",
                positions=[Position(position_id="pos-old", title="Builder", start=parse_partial_date("2023"))],
            ),
        ],
    )
    draft = repo.upsert_upfront_candidate(
        draft, IntakeReviewState(base_revision=0, upfront_facts_reviewed=True), expected_revision=None,
    )
    resolved_ambiguity = MergeAmbiguity(
        ambiguity_id="ambiguity-merged",
        entity_kind="position",
        parent_entity_id="emp-fixture",
        candidate_entity_ids=["pos-old"],
        incoming_entity=Position(position_id="pos-new", title="Builder", start=parse_partial_date("2024")),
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


def test_deleting_project_linked_to_pending_ambiguities_reloads_cleanly_from_sqlite(
    storage: tuple[SQLiteDatabase, SQLiteCandidateRepository, LocalFileArtifactStore],
) -> None:
    db, repo, store = storage
    draft = Candidate(
        candidate_id="candidate-fixture",
        personal_info=PersonalInfo(first_name="Mina", last_name="Example", location=Location(country="Canada")),
        employment=[
            Employment(
                employment_id="emp-fixture",
                company="Synthetic Studio",
                positions=[Position(position_id="pos-old", title="Builder", start=parse_partial_date("2023"))],
            ),
        ],
        projects=[Project(project_id="proj-old", name="Sample", start=parse_partial_date("2023"))],
        skills=[
            CandidateSkill(
                candidate_skill_id="csk-1",
                name="Python",
                position_ids=["pos-old"],
                project_ids=["proj-old"],
            ),
            CandidateSkill(candidate_skill_id="csk-2", name="Python "),
        ],
    )
    draft = repo.upsert_upfront_candidate(
        draft, IntakeReviewState(base_revision=0, upfront_facts_reviewed=True), expected_revision=None,
    )
    pos_amb = MergeAmbiguity(
        ambiguity_id="amb-pos",
        entity_kind="position",
        parent_entity_id="emp-fixture",
        candidate_entity_ids=["pos-old"],
        incoming_entity=Position(position_id="pos-new", title="Builder", start=parse_partial_date("2024")),
        linked_project_ids=("proj-new",),
    )
    proj_amb = MergeAmbiguity(
        ambiguity_id="amb-proj",
        entity_kind="project",
        candidate_entity_ids=["proj-old"],
        incoming_entity=Project(project_id="proj-new", name="Sample", start=parse_partial_date("2024")),
    )
    skill_amb = MergeAmbiguity(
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
                ambiguities=(pos_amb, proj_amb, skill_amb),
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
    reloaded_pos_amb = next(item for item in reloaded[1].ambiguities if item.entity_kind == "position")
    reloaded_skill_amb = next(item for item in reloaded[1].ambiguities if item.entity_kind == "skill")
    assert reloaded_pos_amb.linked_project_ids == ()
    assert isinstance(reloaded_skill_amb.incoming_entity, CandidateSkill)
    assert reloaded_skill_amb.incoming_entity.position_ids == ["pos-old"]
    assert reloaded_skill_amb.incoming_entity.project_ids == []
