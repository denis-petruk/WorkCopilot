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
from job_automation.candidate.domain.merge import (
    apply_human_review_patch,
    build_review_readiness_snapshot,
    validate_review_state,
)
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
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert connection.execute("PRAGMA busy_timeout").fetchone()[0] == 4000
        assert connection.execute("SELECT count(*) FROM schema_migrations").fetchone()[0] == 8
        tables = {
            row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        assert {"candidates", "intake_reviews", "artifacts", "skills", "skill_relations"} <= tables
    assert database.path.stat().st_mode & 0o777 == 0o600


def test_cas_promotion_and_typed_review_survive_restart(storage: Storage) -> None:
    db, repo, store = storage
    draft = _seed(repo)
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
        promote = next_artifact.artifact_id
        with pytest.raises(StaleRevisionError):
            restarted.commit_intake_result(
                candidate=draft, review=review, promote_artifact_id=promote, expected_revision=1, now=_NOW
            )
        with db.transaction() as connection:
            connection.execute(
                "CREATE TRIGGER reject_review BEFORE UPDATE ON intake_reviews "
                "BEGIN SELECT RAISE(ABORT, 'synthetic_failure'); END"
            )
        with pytest.raises(PersistenceError, match="transaction_failed"):
            restarted.commit_intake_result(
                candidate=state[0], review=state[1], promote_artifact_id=promote, expected_revision=2, now=_NOW
            )
        with db.transaction() as connection:
            connection.execute("DROP TRIGGER reject_review")
        assert _artifact_states(db) == {artifact.artifact_id: "active", promote: "pending_import"}
        assert restarted.get_active_candidate() == state
        changed = restarted.commit_intake_result(
            candidate=state[0], review=state[1], promote_artifact_id=promote, expected_revision=2, now=_NOW
        )
    assert changed.revision == 3 and changed.master_artifact_id == next_artifact.artifact_id
    assert _artifact_states(db) == {artifact.artifact_id: "superseded", next_artifact.artifact_id: "active"}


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
    database: SQLiteDatabase,
    payload: dict[str, object],
    *,
    version: int,
    status: str,
    revision: int,
    confirmed_at: str | None = None,
    gaps: list[object] | None = None,
    conflicts: list[object] | None = None,
) -> None:
    """A profile row and its review, as an earlier version wrote them."""
    stamp = _NOW.isoformat()
    candidate_id = payload["candidate_id"]
    with database.transaction() as connection:
        connection.execute(
            "INSERT INTO candidates (schema_version, intake_status, master_artifact_id, payload_json, "
            "updated_at, confirmed_at, revision, candidate_id, created_at) VALUES (?, ?, NULL, ?, ?, ?, ?, ?, ?)",
            (version, status, json.dumps(payload), stamp, confirmed_at, revision, candidate_id, stamp),
        )
        connection.execute(
            "INSERT INTO intake_reviews (candidate_id, base_revision, artifact_id, upfront_facts_reviewed, "
            "gaps_json, ambiguities_json, conflicts_json, updated_at) VALUES (?, ?, NULL, 1, ?, '[]', ?, ?)",
            (candidate_id, revision, json.dumps(gaps or []), json.dumps(conflicts or []), stamp),
        )


def _dated(year: int | None = None, month: int | None = None, kind: str = "year_month") -> dict[str, object]:
    return {"kind": kind if year else "unknown", "year": year, "month": month, "day": None}


def _achievement(summary: str, numeric: float, unit: str) -> dict[str, object]:
    outcome = {
        "numeric": numeric, "change_type": "decrease", "skill": "Python", "evaluation_type": unit,
        "process": "weekly review time",
    }  # fmt: skip
    return {"summary": summary, "outcomes": [outcome]}


def test_loads_and_upgrades_a_v1_record_with_legacy_gaps(tmp_path: Path) -> None:
    database = SQLiteDatabase(tmp_path / "application.db")
    database.apply_migrations()
    address_v1 = {
        "street_number": 42, "street_name": "Harbor Street", "apartment": "3B", "city": "Toronto",
        "province": "ON", "country": "Canada", "postal_code": "M5V 1A1",
    }  # fmt: skip
    link = {
        "link_id": "lnk-1", "platform": "GitHub", "url": "https://forge.example.invalid/maya",
        "purpose": "Portfolio",
    }  # fmt: skip
    position_v1 = {
        "position_id": "pos-1",
        "title": "Developer",
        "normalized_title": "Software Developer",
        "specializations": ["Backend"],
        "start": _dated(2024, 2),
        "end": _dated(2024, 5),
        "responsibilities": ["Maintained intake scripts."],
        "achievements": [_achievement("Cut review time in half.", 50, "%")],
    }
    project_v1 = {
        "project_id": "proj-1", "name": "Verifier", "role": "Author", "project_type": "open_source",
        "start": _dated(), "end": _dated(), "position_id": "pos-1", "links": [], "responsibilities": [],
        "achievements": [],
    }  # fmt: skip
    skill_v1 = {
        "candidate_skill_id": "csk-1", "name": "Python", "category": "Languages", "years_of_experience": 2.0,
        "position_ids": ["pos-1"], "project_ids": ["proj-1"],
    }  # fmt: skip
    education_v1 = {
        "education_id": "edu-1", "school": "Harbor College", "level": "Diploma", "degree": "",
        "field_of_study": "Computing Systems", "start": _dated(), "end": _dated(2027, 9),
    }  # fmt: skip
    credential_v1 = {
        "credential_id": "cred-1", "name": "Data Workshop", "date_achieved": _dated(2025, 11),
        "description": "Practised SQL joins.",
    }  # fmt: skip
    legacy: dict[str, object] = {
        "candidate_id": "cand-legacy",
        "personal_info": {"first_name": "Maya", "last_name": "Lin", "location": address_v1},
        "application_profile": {"notice_period_days": 0, "available_from": _dated(2026, 7)},
        "links": [link],
        "employment": [{"employment_id": "emp-1", "company": "Harbor Tools", "positions": [position_v1]}],
        "projects": [project_v1],
        "skills": [skill_v1],
        "education": [education_v1],
        "credentials": [credential_v1],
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
    legacy_conflict = {
        "conflict_id": "conflict-ach-1",
        "target_entity_id": "pos-1",
        "field_key": "position:pos-1.achievements",
        "value_type": "achievements",
        "existing_value": [_achievement("Cut review time in half.", 50, "%")],
        "incoming_value": [_achievement("Cut review time from 4 hours to 2.", 2, "hours")],
        "resolution_status": "pending",
        "resolved_at": None,
    }
    _insert_stored(database, legacy, version=1, status="in_review", revision=4, conflicts=[legacy_conflict])

    candidate, review = _reload(database)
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
        "42 Harbor Street", "3B", "Toronto", "ON",
    )  # fmt: skip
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
        "Harbor College", "Computing Systems", "Diploma",
    )  # fmt: skip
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
    retired = "legacy_field_retired:project_dates_and_position_link"
    project_gap = ("projects", retired, json.dumps({"proj-1": {"position_id": "pos-1"}}, sort_keys=True))
    assert project_gap in gaps
    retired_gap = next(gap for gap in review.gaps if gap.reason == retired)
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


def test_rejects_future_candidate_schema_and_invalid_review_payload(storage: Storage) -> None:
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


def _delete_after_import(storage: Storage, imported: Candidate, entity_id: str) -> _State:
    """Delete one entry through the review patch, save, and read it back."""
    db = storage[0]
    restarted = SQLiteCandidateRepository(SQLiteDatabase(db.path))
    state = restarted.get_active_candidate()
    assert state is not None and state[1] is not None
    patch = ReviewPatchCommand(
        candidate_id=imported.candidate_id, expected_revision=imported.revision, delete_entity_ids=(entity_id,)
    )
    review = state[1].model_copy(update={"base_revision": imported.revision})
    updated, updated_review = apply_human_review_patch(state[0], review, patch, now=_NOW)
    restarted.save_review_update(candidate=updated, review=updated_review, expected_revision=imported.revision)
    return _reload(db)


def _builder_ambiguity(ambiguity_id: str, **changes: object) -> MergeAmbiguity:
    """A second 'Builder' position that may be the stored one."""
    return MergeAmbiguity(
        ambiguity_id=ambiguity_id,
        entity_kind="position",
        parent_entity_id="emp-fixture",
        candidate_entity_ids=["pos-old"],
        incoming_entity=Position(position_id="pos-new", title="Builder", start_date="2024"),
    ).model_copy(update=changes)


def test_deleting_position_target_reloads_cleanly_from_sqlite(storage: Storage) -> None:
    _, repo, store = storage
    draft = _seed(repo)
    resolved = _builder_ambiguity(
        "ambiguity-merged", resolution_status="merged_into_existing", resolved_target_id="pos-old",
        resolved_at=_NOW,
    )
    imported, _ = _import(
        repo, store, draft.model_copy(update={"intake_status": "in_review"}),
        IntakeReviewState(base_revision=1, upfront_facts_reviewed=True, ambiguities=(resolved,)),
        expected_revision=1,
    )

    candidate, review = _delete_after_import(storage, imported, "pos-old")
    assert candidate.employment[0].positions == []
    assert review.ambiguities == ()


def test_database_rejects_unsafe_sidecar(tmp_path: Path) -> None:
    db = SQLiteDatabase(tmp_path / "application.db")
    target = tmp_path / "synthetic-target"
    target.write_bytes(b"untouched")
    sidecar = tmp_path / "application.db-wal"
    sidecar.symlink_to(target)
    with pytest.raises(PathTraversalError):
        db.apply_migrations()
    assert target.read_bytes() == b"untouched"


def test_deleting_project_unlinks_pending_ambiguities_from_sqlite(storage: Storage) -> None:
    _, repo, store = storage
    projects = [Project(project_id="proj-old", name="Sample"), Project(project_id="proj-new", name="Sample")]
    linked = CandidateSkill(
        candidate_skill_id="csk-1", name="Python", position_ids=["pos-old"], project_ids=["proj-old"]
    )
    skills = [linked, CandidateSkill(candidate_skill_id="csk-2", name="Python")]
    draft = _seed(repo, _draft().model_copy(update={"projects": projects, "skills": skills}))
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
        incoming_entity=linked.model_copy(update={"candidate_skill_id": "csk-new"}),
    )
    ambiguities = (
        _builder_ambiguity("amb-pos", linked_project_ids=("proj-new",)), project_ambiguity, skill_ambiguity
    )
    imported, _ = _import(
        repo, store, draft.model_copy(update={"intake_status": "in_review"}),
        IntakeReviewState(base_revision=1, upfront_facts_reviewed=True, ambiguities=ambiguities),
        expected_revision=1,
    )

    _, review = _delete_after_import(storage, imported, "proj-old")
    positions = [item for item in review.ambiguities if item.entity_kind == "position"]
    skill_items = [item for item in review.ambiguities if item.entity_kind == "skill"]
    assert positions[0].linked_project_ids == ()
    incoming = skill_items[0].incoming_entity
    assert isinstance(incoming, CandidateSkill)
    assert incoming.position_ids == ["pos-old"]
    assert incoming.project_ids == []


def test_upfront_candidate_location_round_trips_on_disk(storage: Storage) -> None:
    db, repo, _ = storage
    home = Location(street="42 Harbor Street", unit="3B", city="Toronto", region="ON", country="Canada")
    info = PersonalInfo(first_name="Mina", last_name="Example", email="mina@example.invalid", location=home)
    repo.upsert_upfront_candidate(
        _draft().model_copy(update={"personal_info": info}), IntakeReviewState(base_revision=0),
        expected_revision=None,
    )
    candidate, _ = _reload(db)
    location = candidate.personal_info.location
    assert location is not None
    assert (location.street, location.unit, location.city, location.region, location.country) == (
        "42 Harbor Street", "3B", "Toronto", "ON", "Canada",
    )  # fmt: skip
    assert candidate.personal_info.email == "mina@example.invalid"


def test_v1_outcome_float_renders_like_the_design_example() -> None:
    position = {
        "position_id": "pos-1",
        "title": "Developer",
        "start": {"kind": "year_month", "year": 2024, "month": 2},
        "end": {"kind": "year_month", "year": 2024, "month": 5},
        "achievements": [_achievement("Cut review time in half.", 50.0, "%")],
    }
    candidate, review = upgrade_persisted_candidate(
        1,
        {
            "candidate_id": "cand-float",
            "personal_info": {"first_name": "Maya", "last_name": "Lin", "location": {"country": "Canada"}},
            "employment": [{"employment_id": "emp-1", "company": "Harbor Tools", "positions": [position]}],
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
    remote = {
        "position_id": "pos-1", "title": "Dev", "location": "Remote (Canada)", "start_date": "2024-01",
        "end_date": "2024-06", "is_current": False,
    }  # fmt: skip
    unparsed = {
        "position_id": "pos-2", "title": "Lead", "location": "EMEA", "start_date": "2024-07", "is_current": True,
    }  # fmt: skip
    project = {
        "project_id": "proj-1", "name": "Verifier", "start_date": "2024-02", "end_date": "2024-05",
        "is_current": False, "position_id": "pos-1",
    }  # fmt: skip
    v2_payload: dict[str, object] = {
        "candidate_id": "cand-v2",
        "personal_info": {"first_name": "Maya", "last_name": "Lin", "location": {"country": "Canada"}},
        "employment": [{"employment_id": "emp-1", "company": "Harbor Tools", "positions": [remote, unparsed]}],
        "projects": [project],
        "confirmed_fields": [
            "personal_info.first_name", "project:proj-1.start_date", "position:pos-1.location",
        ],  # fmt: skip
        "cleared_fields": ["project:proj-1.end_date"],
        "deleted_entity_keys": ["project:old proj::2023"],
    }
    date_gap = {
        "gap_id": "gap-proj-date", "field_key": "project:proj-1.start_date", "reason": "date_precision_unknown",
        "blocking": False,
    }  # fmt: skip
    _insert_stored(
        database, v2_payload, version=2, status="ready", revision=2, confirmed_at=_NOW.isoformat(), gaps=[date_gap]
    )
    candidate, review = _reload(database)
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


def _v2_payload(**changes: object) -> dict[str, object]:
    return {**_draft().model_dump(mode="json"), "schema_version": 2, **changes}


def _v2_ambiguity(ambiguity_id: str, position_id: str, location: str) -> dict[str, object]:
    incoming = Position(position_id=position_id, title="Builder", start_date="2024").model_dump(mode="json")
    return {
        "ambiguity_id": ambiguity_id,
        "entity_kind": "position",
        "parent_entity_id": "emp-fixture",
        "candidate_entity_ids": ["pos-old"],
        "incoming_entity": {**incoming, "location": location},
    }


def test_v2_pending_position_ambiguity_unparsed_location_remains_readable() -> None:
    review_payload = {"base_revision": 0, "ambiguities": [_v2_ambiguity("amb-incoming", "pos-incoming", "EMEA")]}
    candidate, review = upgrade_persisted_candidate(2, _v2_payload(), review_payload)
    assert review is not None
    validate_review_state(candidate, review)
    assert any(
        g.field_key == "employment" and g.reason == "location_unparsed" and not g.blocking for g in review.gaps
    )


def test_v2_multiple_ambiguity_locations_preserve_each_gap() -> None:
    ambiguities = [_v2_ambiguity(f"amb-{i}", f"pos-{i}", location) for i, location in enumerate(("EMEA", "APAC"))]
    _, review = upgrade_persisted_candidate(2, _v2_payload(), {"base_revision": 0, "ambiguities": ambiguities})
    assert review is not None
    gaps = [gap for gap in review.gaps if gap.field_key == "employment" and gap.reason == "location_unparsed"]
    assert {gap.detail for gap in gaps} == {"EMEA", "APAC"}
    assert len({gap.gap_id for gap in gaps}) == 2


def test_v2_position_location_conflict_preserves_each_unparsed_value() -> None:
    position = {"position_id": "pos-1", "title": "Builder", "start_date": "2024", "location": "LATAM"}
    employment = [{"employment_id": "emp-1", "company": "Example", "positions": [position]}]
    conflict = {
        "conflict_id": "conflict-1", "target_entity_id": "pos-1", "field_key": "position:pos-1.location",
        "value_type": "string", "existing_value": "EMEA", "incoming_value": "APAC",
    }  # fmt: skip
    review_payload = {"base_revision": 0, "conflicts": [conflict]}
    _, review = upgrade_persisted_candidate(2, _v2_payload(employment=employment), review_payload)
    assert review is not None
    gaps = [
        gap for gap in review.gaps
        if gap.field_key == "position:pos-1.location" and gap.reason == "location_unparsed"
    ]  # fmt: skip
    assert {gap.detail for gap in gaps} == {"LATAM", "EMEA", "APAC"}
    assert len({gap.gap_id for gap in gaps}) == 3


def test_v2_project_tombstone_preserves_delimiters_in_name() -> None:
    deleted = ["project:tools::parser::2022", "project:tools::2023"]
    candidate, _ = upgrade_persisted_candidate(2, _v2_payload(deleted_entity_keys=deleted), None)
    assert candidate.deleted_entity_keys == frozenset({"project:tools::parser", "project:tools"})


@pytest.mark.parametrize(("first", "fresh_writer"), [("she/her", False), ("he/him", True)])
def test_profile_writer_saves_pronouns_once_and_never_overwrites(
    storage: Storage, first: str, fresh_writer: bool
) -> None:
    # S34-04: the first save persists; a repeat, even by a new writer on a new connection, changes nothing.
    db, repo, _ = storage
    _seed(repo)
    writer = CandidateProfileWriter(repo)
    writer.save_pronouns(first)
    if fresh_writer:
        writer = CandidateProfileWriter(SQLiteCandidateRepository(SQLiteDatabase(db.path)))
    writer.save_pronouns("they/them")
    assert _reload(db)[0].application_profile.pronouns == first


def test_profile_writer_without_profile_raises_profile_write_error(storage: Storage) -> None:
    # S34-04 failure path: no active candidate means nothing to write to; the error is the port's error type.
    _, repo, _ = storage
    with pytest.raises(ProfileWriteError):
        CandidateProfileWriter(repo).save_pronouns("she/her")
