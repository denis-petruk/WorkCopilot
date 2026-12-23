"""Synthetic on-disk SQLite, older-format and artifact tests with no inference or network."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pytest

from job_automation.candidate.domain.intake import IntakeReviewState, PendingArtifact
from job_automation.candidate.domain.models import (
    Candidate,
    Employment,
    Location,
    PersonalInfo,
    Position,
    intake_gap,
)
from job_automation.candidate.domain.review import build_review_readiness_snapshot
from job_automation.forms.ports import ProfileWriteError
from job_automation.infrastructure.storage.artifact_store import LocalFileArtifactStore
from job_automation.infrastructure.storage.candidate_repo import CandidateProfileWriter, SQLiteCandidateRepository
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.shared.errors import (
    CandidateNotReadyError,
    PathTraversalError,
    PersistenceError,
    SchemaVersionMismatchError,
    SingleActiveCandidateError,
    StaleRevisionError,
)

_NOW = datetime(2026, 12, 5, tzinfo=UTC)
_RAW = b"Synthetic resume fixture"
_FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "before_replace"
_PRAGMAS = ("journal_mode", "foreign_keys", "busy_timeout")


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
    position = Position(position_id="pos-old", title="Builder", start_date="2023")
    return Candidate(
        candidate_id="candidate-fixture",
        personal_info=PersonalInfo(first_name="Mina", last_name="Example", location=Location(country="Canada")),
        employment=[Employment(employment_id="emp-fixture", company="Synthetic Studio", positions=[position])],
    )


Storage = tuple[SQLiteDatabase, SQLiteCandidateRepository, LocalFileArtifactStore]
_State = tuple[Candidate, IntakeReviewState]


@pytest.fixture
def storage(tmp_path: Path) -> Storage:
    db = SQLiteDatabase(tmp_path / "application.db")
    assert db.apply_migrations() == (1, 2, 3, 4, 5, 6, 7, 8)
    return db, SQLiteCandidateRepository(db), LocalFileArtifactStore(tmp_path)


def _seed(repo: SQLiteCandidateRepository, draft: Candidate | None = None) -> Candidate:
    review = IntakeReviewState(base_revision=0, upfront_facts_reviewed=True)
    return repo.upsert_upfront_candidate(draft or _draft(), review, expected_revision=None)


def _import(
    repo: SQLiteCandidateRepository,
    store: LocalFileArtifactStore,
    candidate: Candidate,
    review: IntakeReviewState,
    *,
    expected_revision: int | None,
) -> tuple[Candidate, str]:
    """Reserve, write and commit one résumé; returns the saved profile and the artifact id."""
    artifact = _artifact()
    with store.import_lock() as acquired:
        assert acquired
        repo.reserve_pending_artifact(artifact)
        store.write_reserved_artifact(artifact, _RAW)
        saved = repo.commit_intake_result(
            candidate=candidate, review=review, promote_artifact_id=artifact.artifact_id,
            expected_revision=expected_revision, now=_NOW,
        )
    return saved, artifact.artifact_id


def _reload(db: SQLiteDatabase) -> _State:
    """What a new process reads."""
    state = SQLiteCandidateRepository(SQLiteDatabase(db.path)).get_active_candidate()
    assert state is not None and state[1] is not None
    return state[0], state[1]


def _artifact_states(db: SQLiteDatabase) -> dict[str, str]:
    with db.transaction(write=False) as connection:
        return dict(connection.execute("SELECT artifact_id, status FROM artifacts").fetchall())


def test_migration_is_atomic_idempotent_and_configures_each_connection(tmp_path: Path) -> None:
    database = SQLiteDatabase(tmp_path / "application.db", busy_timeout_ms=4000)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(database.apply_migrations)
        second = pool.submit(database.apply_migrations)
        assert sorted((first.result(), second.result())) == [(), (1, 2, 3, 4, 5, 6, 7, 8)]
    with database.transaction(write=False) as connection:
        pragmas = [connection.execute(f"PRAGMA {p}").fetchone()[0] for p in _PRAGMAS]
        assert pragmas == ["wal", 1, 4000]
    assert database.path.stat().st_mode & 0o777 == 0o600


def test_cas_promotion_and_typed_review_survive_restart(storage: Storage) -> None:
    db, repo, store = storage
    draft = _seed(repo)
    assert draft.revision == 1
    with pytest.raises(SingleActiveCandidateError):
        _seed(repo, Candidate(candidate_id="second"))
    gap = intake_gap("position:pos-old.end_date", "date_precision_unknown")
    review = IntakeReviewState(base_revision=1, upfront_facts_reviewed=True, gaps=(gap,))
    in_review = draft.model_copy(update={"intake_status": "in_review"})
    candidate, first = _import(repo, store, in_review, review, expected_revision=1)
    path = _path(store, f"artifacts/master/{first}.txt")
    assert path.read_bytes() == _RAW and path.stat().st_mode & 0o777 == 0o600
    with db.transaction(write=False) as connection:
        assert connection.execute("SELECT original_filename FROM artifacts").fetchone()[0] == "example.txt"
    assert candidate.revision == 2 and candidate.master_artifact_id == first
    state = _reload(db)
    assert state[0] == candidate and state[1] == review.model_copy(update={"base_revision": 2})

    pending = _artifact()
    with store.import_lock() as acquired:
        assert acquired
        repo.reserve_pending_artifact(pending)
        store.write_reserved_artifact(pending, _RAW)
        commit = partial(repo.commit_intake_result, promote_artifact_id=pending.artifact_id, now=_NOW)
        with pytest.raises(StaleRevisionError):
            commit(candidate=draft, review=review, expected_revision=1)
        with db.transaction() as connection:
            connection.execute(
                "CREATE TRIGGER reject_review BEFORE UPDATE ON intake_reviews "
                "BEGIN SELECT RAISE(ABORT, 'synthetic_failure'); END"
            )
        with pytest.raises(PersistenceError, match="transaction_failed"):
            commit(candidate=state[0], review=state[1], expected_revision=2)
        with db.transaction() as connection:
            connection.execute("DROP TRIGGER reject_review")
        assert _artifact_states(db) == {first: "active", pending.artifact_id: "pending_import"}
        assert _reload(db) == state
        changed = commit(candidate=state[0], review=state[1], expected_revision=2)
    assert changed.revision == 3 and changed.master_artifact_id == pending.artifact_id
    assert _artifact_states(db) == {first: "superseded", pending.artifact_id: "active"}


def test_ready_requires_import_and_confirmation_of_saved_review(storage: Storage) -> None:
    _, repo, store = storage
    review = IntakeReviewState(base_revision=0, upfront_facts_reviewed=True)
    candidate = _draft().model_copy(update={"intake_status": "in_review"})
    ready = candidate.confirm_ready(_NOW, review_state=build_review_readiness_snapshot(candidate, review))
    with pytest.raises(CandidateNotReadyError):
        repo.upsert_upfront_candidate(ready, review, expected_revision=None)

    imported, _ = _import(repo, store, candidate, review, expected_revision=None)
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


def _insert_stored(
    database: SQLiteDatabase, payload: str, *, version: int, status: str, gaps: str = "[]"
) -> str:
    """A profile row and its review, as another version wrote them; returns its id."""
    stamp, candidate_id = _NOW.isoformat(), "cand-stored"
    with database.transaction() as connection:
        connection.execute(
            "INSERT INTO candidates (schema_version, intake_status, master_artifact_id, payload_json, "
            "updated_at, confirmed_at, revision, candidate_id, created_at) VALUES (?, ?, NULL, ?, ?, ?, ?, ?, ?)",
            (version, status, payload, stamp, None, 4, candidate_id, stamp),
        )
        connection.execute(
            "INSERT INTO intake_reviews (candidate_id, base_revision, artifact_id, upfront_facts_reviewed, "
            "gaps_json, ambiguities_json, conflicts_json, updated_at) VALUES (?, 4, NULL, 1, ?, '[]', '[]', ?)",
            (candidate_id, gaps, stamp),
        )
    return candidate_id


@pytest.mark.parametrize("version", [1, 2])
def test_an_older_format_is_left_alone_until_a_new_upload_supersedes_it(storage: Storage, version: int) -> None:
    db, repo, store = storage
    old_payload = '{"personal_info": {"first_name": "Maya"}, "interests": {"items": ["Automated testing"]}}'
    old = _insert_stored(db, old_payload, version=version, status="ready")

    assert repo.get_active_candidate() is None and repo.has_outdated_profile()

    draft = _draft().model_copy(update={"intake_status": "in_review"})
    saved, _ = _import(repo, store, draft, IntakeReviewState(base_revision=0), expected_revision=None)

    assert _reload(db)[0] == saved and not repo.has_outdated_profile()
    with db.transaction(write=False) as connection:
        kept = connection.execute("SELECT * FROM candidates WHERE candidate_id = ?", (old,)).fetchone()
    assert (kept["payload_json"], kept["schema_version"], kept["is_active"]) == (old_payload, version, 0)


def test_a_profile_saved_by_the_merging_build_loads_without_its_merge_fields(tmp_path: Path) -> None:
    """The fixture was written by the code at 47307a9: it holds conflicts, open questions and deleted entries."""
    fixture = json.loads((_FIXTURES / "schema3_profile.json").read_text(encoding="utf-8"))
    row, review_row = fixture["candidate"], fixture["review"]
    payload = json.loads(row["payload_json"])
    assert payload["cleared_fields"] and payload["deleted_entity_keys"] and payload["typed_ids"]
    assert json.loads(review_row["ambiguities_json"]) and json.loads(review_row["conflicts_json"])
    database = SQLiteDatabase(tmp_path / "application.db")
    database.apply_migrations()
    with database.transaction() as connection:
        for table, values in (("candidates", row), ("intake_reviews", review_row)):
            columns, marks = ", ".join(values), ", ".join("?" * len(values))
            connection.execute(f"INSERT INTO {table} ({columns}) VALUES ({marks})", tuple(values.values()))

    candidate, review = _reload(database)

    assert candidate.personal_info.phone_number == "416-555-0199"  # the owner's correction
    assert candidate.application_profile.pronouns == "they/them"
    assert [p.name for p in candidate.projects] == ["Hand Added"]
    assert review.gaps and review.base_revision == candidate.revision


def test_rejects_future_candidate_schema_and_invalid_review_payload(storage: Storage) -> None:
    db, repo, _ = storage
    repo.upsert_upfront_candidate(_draft(), IntakeReviewState(base_revision=0), expected_revision=None)
    with db.transaction() as connection:
        connection.execute("UPDATE intake_reviews SET gaps_json = ?", ('["SYNTHETIC_INVALID"]',))
    with pytest.raises(PersistenceError, match="invalid_persisted_payload") as invalid:
        repo.get_active_candidate()
    assert "SYNTHETIC_INVALID" not in str(invalid.value)
    with db.transaction(write=False) as connection:
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(candidates)")}
        assert not {"first_name", "last_name", "country"} & columns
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
    tmp_path: Path, storage: Storage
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


def test_artifact_paths_and_bytes_are_validated(storage: Storage) -> None:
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


def test_database_rejects_unsafe_sidecar(tmp_path: Path) -> None:
    db = SQLiteDatabase(tmp_path / "application.db")
    target = tmp_path / "synthetic-target"
    target.write_bytes(b"untouched")
    sidecar = tmp_path / "application.db-wal"
    sidecar.symlink_to(target)
    with pytest.raises(PathTraversalError):
        db.apply_migrations()
    assert target.read_bytes() == b"untouched"


def test_profile_writer_saves_pronouns_once_and_never_overwrites(storage: Storage) -> None:
    db, repo, _ = storage
    with pytest.raises(ProfileWriteError):  # no profile yet
        CandidateProfileWriter(repo).save_pronouns("she/her")
    _seed(repo)
    CandidateProfileWriter(repo).save_pronouns("she/her")
    CandidateProfileWriter(SQLiteCandidateRepository(SQLiteDatabase(db.path))).save_pronouns("they/them")
    assert _reload(db)[0].application_profile.pronouns == "she/her"
