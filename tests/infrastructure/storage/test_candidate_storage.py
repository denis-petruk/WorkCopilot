"""Synthetic on-disk SQLite and older-format tests with no inference or network."""

from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import pytest

from job_automation.candidate.domain.models import Candidate, Employment, Location, PersonalInfo, Position
from job_automation.infrastructure.storage.candidate_repo import SQLiteCandidateRepository
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.shared.errors import (
    PathTraversalError,
    PersistenceError,
    SchemaVersionMismatchError,
    SingleActiveCandidateError,
    StaleRevisionError,
)

_NOW = datetime(2026, 12, 5, tzinfo=UTC)
_FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "before_replace"
_PRAGMAS = ("journal_mode", "foreign_keys", "busy_timeout")
_Storage = tuple[SQLiteDatabase, SQLiteCandidateRepository]


def _draft() -> Candidate:
    position = Position(position_id="pos-old", title="Builder", start_date="2023")
    return Candidate(
        candidate_id="candidate-fixture",
        personal_info=PersonalInfo(first_name="Mina", last_name="Example", location=Location(country="Canada")),
        employment=[Employment(employment_id="emp-fixture", company="Synthetic Studio", positions=[position])],
    )


@pytest.fixture
def storage(tmp_path: Path) -> _Storage:
    db = SQLiteDatabase(tmp_path / "application.db")
    assert db.apply_migrations() == (1, 2, 3, 4, 5, 6, 7, 8)
    return db, SQLiteCandidateRepository(db)


def _reload(db: SQLiteDatabase) -> Candidate:
    """What a new process reads."""
    found = SQLiteCandidateRepository(SQLiteDatabase(db.path)).get_active_candidate()
    assert found is not None
    return found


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


def test_each_save_is_a_new_revision_of_the_one_profile(storage: _Storage) -> None:
    db, repo = storage
    saved = repo.save(_draft(), expected_revision=None)
    assert saved.revision == 1 and _reload(db) == saved
    with pytest.raises(SingleActiveCandidateError):
        repo.save(Candidate(candidate_id="second"), expected_revision=None)
    changed = repo.save(saved.model_copy(update={"professional_summary": "Builder."}), expected_revision=1)
    assert changed.revision == 2
    for stale in (saved, changed.model_copy(update={"candidate_id": "second"})):
        with pytest.raises(StaleRevisionError):  # someone else saved in between
            repo.save(stale, expected_revision=1 if stale is saved else 2)
    assert _reload(db) == changed


def _insert_stored(
    database: SQLiteDatabase, payload: str, *, version: int, status: str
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
            "gaps_json, ambiguities_json, conflicts_json, updated_at) VALUES (?, 4, NULL, 1, '[]', '[]', '[]', ?)",
            (candidate_id, stamp),
        )
    return candidate_id


@pytest.mark.parametrize("version", [1, 2])
def test_an_older_format_is_left_alone_until_a_new_upload_supersedes_it(storage: _Storage, version: int) -> None:
    db, repo = storage
    old_payload = '{"personal_info": {"first_name": "Maya"}, "interests": {"items": ["Automated testing"]}}'
    old = _insert_stored(db, old_payload, version=version, status="ready")
    assert repo.get_active_candidate() is None and repo.has_outdated_profile()

    saved = repo.save(_draft(), expected_revision=None)

    assert _reload(db) == saved and not repo.has_outdated_profile()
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

    candidate = _reload(database)

    assert candidate.personal_info.phone_number == "416-555-0199"  # the owner's correction
    assert candidate.application_profile.pronouns == "they/them"
    assert [p.name for p in candidate.projects] == ["Hand Added"]
    assert SQLiteCandidateRepository(database).save(candidate, expected_revision=candidate.revision)


def test_an_unreadable_or_future_profile_is_refused_without_its_content(storage: _Storage) -> None:
    db, repo = storage
    repo.save(_draft(), expected_revision=None)
    with db.transaction() as connection:
        connection.execute("UPDATE candidates SET payload_json = ?", ('{"links": "SYNTHETIC_INVALID"}',))
    with pytest.raises(PersistenceError, match="invalid_persisted_payload") as invalid:
        repo.get_active_candidate()
    assert "SYNTHETIC_INVALID" not in str(invalid.value)
    with db.transaction() as connection:
        connection.execute("UPDATE candidates SET schema_version = ?", (4,))
    with pytest.raises(SchemaVersionMismatchError):
        repo.get_active_candidate()


def test_database_rejects_unsafe_sidecar(tmp_path: Path) -> None:
    db = SQLiteDatabase(tmp_path / "application.db")
    target = tmp_path / "synthetic-target"
    target.write_bytes(b"untouched")
    sidecar = tmp_path / "application.db-wal"
    sidecar.symlink_to(target)
    with pytest.raises(PathTraversalError):
        db.apply_migrations()
    assert target.read_bytes() == b"untouched"


def test_a_sidecar_that_is_just_being_deleted_does_not_stop_a_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = SQLiteDatabase(tmp_path / "application.db")
    database.apply_migrations()
    real = Path.lstat

    def vanishing(path: Path) -> os.stat_result:
        if not path.name.endswith("-wal"):
            return real(path)
        fields = list(real(database.path))
        fields[3] = 0  # st_nlink: the name is gone, the file is not yet
        return os.stat_result(fields)

    monkeypatch.setattr(Path, "lstat", vanishing)
    with database.transaction(write=False) as connection:
        assert connection.execute("SELECT 1").fetchone()[0] == 1
