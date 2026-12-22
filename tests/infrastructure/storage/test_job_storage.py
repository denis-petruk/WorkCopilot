from __future__ import annotations

from pathlib import Path

import pytest

from job_automation.infrastructure.storage.job_repo import SQLiteJobRepository
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.jobs.domain.models import JobPreferences, JobPreferencesPayload, SearchScope, SearchTarget
from job_automation.shared.errors import StaleRevisionError


def test_preferences_cas_and_migration(tmp_path: Path) -> None:
    db = SQLiteDatabase(tmp_path / "application.db")
    assert db.apply_migrations() == (1, 2, 3, 4, 5, 6, 7, 8)
    assert db.apply_migrations() == ()
    with db.transaction() as con:
        con.execute(
            "INSERT INTO candidates(candidate_id, schema_version, revision, intake_status, is_active, "
            "payload_json, created_at, updated_at) VALUES (?, 2, 0, 'draft', 1, '{}', 'now', 'now')",
            ("candidate",),
        )
    payload = JobPreferencesPayload(
        schema_version=1,
        targets=(SearchTarget(title="Engineer"),),
        scopes=(SearchScope(country_code="CA", work_mode="remote"),),
    )
    repo = SQLiteJobRepository(db)
    prefs = JobPreferences(preferences_id="p", candidate_id="candidate", revision=1, payload=payload)
    assert repo.create_preferences(prefs) == prefs
    updated = repo.replace_preferences("p", 1, payload.model_copy(update={"expand_titles": True}))
    assert updated.revision == 2
    with pytest.raises(StaleRevisionError):
        repo.replace_preferences("p", 1, payload)


def test_checkpoint_rejects_stale_run_and_keeps_first_commit(tmp_path: Path) -> None:
    import hashlib

    from job_automation.jobs.domain.models import Job, JobAlias, JobDescription, JobPostingFacts, JobSourceKey
    from job_automation.jobs.ports import JobSearchResultEntry, JobSearchRun, QueuedJob, SearchResumeUnavailable

    db = SQLiteDatabase(tmp_path / "application.db")
    db.apply_migrations()
    with db.transaction() as con:
        con.execute(
            "INSERT INTO candidates(candidate_id, schema_version, revision, intake_status, is_active, "
            "payload_json, created_at, updated_at) VALUES (?, 2, 0, 'draft', 1, '{}', 'now', 'now')",
            ("candidate",),
        )
    payload = JobPreferencesPayload(
        schema_version=1,
        targets=(SearchTarget(title="Engineer"),),
        scopes=(SearchScope(country_code="CA", work_mode="remote"),),
    )
    repo = SQLiteJobRepository(db)
    repo.create_preferences(JobPreferences(preferences_id="p", candidate_id="candidate", revision=1, payload=payload))
    key = JobSourceKey(provider="indeed", provider_job_id="id-1")
    description = JobDescription(
        source=key, text="Example job", sha256=hashlib.sha256(b"Example job").hexdigest(), sanitizer_version=1
    )
    job = Job(
        schema_version=1,
        job_id="job",
        revision=1,
        canonical_source=key,
        aliases=(JobAlias(source=key, url="https://indeed.com/viewjob?id=id-1"),),
        fingerprint=None,
        posting=JobPostingFacts(title="Engineer", company="Example", remote_country_codes=("CA",)),
        description=description,
    )
    entry = JobSearchResultEntry(
        run_id="run",
        preferences_id="p",
        preferences_revision=1,
        job_id="job",
        job_revision=1,
        queue_position=1,
        extraction_status="pending",
    )
    run = JobSearchRun(
        run_id="run",
        preferences_id="p",
        preferences_revision=1,
        revision=1,
        phase="queueing",
        preparation_contract="contract",
        coverage_json="[]",
        expected_queue_count=1,
    )
    repo.begin_run(run, (QueuedJob(job=job, entry=entry),))
    from job_automation.shared.errors import PersistenceError

    with pytest.raises(PersistenceError):
        repo.append_chunk(run, (QueuedJob(job=job, entry=entry),))
    assert len(repo.list_entries(run)) == 1
    repo.set_phase(run, "preparing")
    assert repo.read_pending(run, "job") == job
    repo.set_phase(run, "interrupted_preparing")
    with pytest.raises(SearchResumeUnavailable):
        repo.resume_run("p", 1, "run", "different-contract")
    assert repo.resume_run("p", 1, "run", "contract").phase == "preparing"
    from job_automation.jobs.domain.models import JobRequirements, JobRequirementsSnapshot

    snapshot = JobRequirementsSnapshot(
        source=key, description_sha256=description.sha256, sanitizer_version=1,
        prompt_version="v1", model_contract="synthetic",
        requirements=JobRequirements(schema_version=1, coverage="none_stated", administrative=(),
                                     professional=(), experience=()),
    )
    updated = job.model_copy(update={"requirements": snapshot})
    repo.save_outcome(run, updated, entry.model_copy(update={"extraction_status": "ready"}))
    stored = repo.read_ready(run, "job")
    assert stored.description == description and stored.requirements == snapshot and stored.revision == 2
    assert repo.list_entries(run)[0].job_revision == 2
    repo.replace_preferences("p", 1, payload.model_copy(update={"expand_titles": True}))
    with pytest.raises(StaleRevisionError):
        repo.read_pending(run, "job")
    with pytest.raises(StaleRevisionError):
        repo.append_chunk(run, ())
    assert repo.cleanup_orphaned() == 1
    with db.transaction(write=False) as con:
        assert con.execute("SELECT description_json FROM jobs WHERE job_id = ?", ("job",)).fetchone()[0] is None


def test_incomplete_queue_cannot_start_preparation(tmp_path: Path) -> None:
    from job_automation.jobs.ports import JobSearchRun

    db = SQLiteDatabase(tmp_path / "application.db")
    db.apply_migrations()
    with db.transaction() as con:
        con.execute(
            "INSERT INTO candidates(candidate_id, schema_version, revision, intake_status, is_active, "
            "payload_json, created_at, updated_at) VALUES (?, 2, 0, 'draft', 1, '{}', 'now', 'now')",
            ("c",),
        )
    repo = SQLiteJobRepository(db)
    payload = JobPreferencesPayload(
        schema_version=1,
        targets=(SearchTarget(title="Engineer"),),
        scopes=(SearchScope(country_code="CA", work_mode="remote"),),
    )
    repo.create_preferences(JobPreferences(preferences_id="p", candidate_id="c", revision=1, payload=payload))
    run = JobSearchRun(
        run_id="run",
        preferences_id="p",
        preferences_revision=1,
        revision=1,
        phase="queueing",
        preparation_contract="contract",
        coverage_json="[]",
        expected_queue_count=2,
    )
    repo.begin_run(run, ())
    with pytest.raises(StaleRevisionError, match="incomplete_queue"):
        repo.set_phase(run, "preparing")
    current = repo.current_run("p")
    assert current is not None and current.phase == "queueing"


def test_stage_two_upgrade_and_mid_migration_failure_are_atomic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from importlib.resources import files

    import job_automation.infrastructure.storage.sqlite as storage_module

    db = SQLiteDatabase(tmp_path / "application.db")
    migrations = storage_module._MIGRATIONS
    monkeypatch.setattr(storage_module, "_MIGRATIONS", migrations[:2])
    assert db.apply_migrations() == (1, 2)
    monkeypatch.setattr(storage_module, "_MIGRATIONS", migrations)
    sql = files("job_automation.infrastructure.storage").joinpath("migrations", migrations[2]).read_text()
    staged = tmp_path / "synthetic_resources" / "migrations"
    staged.mkdir(parents=True)
    (staged / migrations[2]).write_text(sql + "\nINSERT INTO missing_synthetic_table VALUES (1);\n")
    monkeypatch.setattr(storage_module, "files", lambda _package: staged.parent)
    from job_automation.shared.errors import PersistenceError

    with pytest.raises(PersistenceError):
        db.apply_migrations()
    with db.transaction(write=False) as con:
        assert con.execute("SELECT count(*) FROM schema_migrations").fetchone()[0] == 2
        assert con.execute("SELECT name FROM sqlite_master WHERE name='job_preferences'").fetchone() is None
    monkeypatch.undo()
    assert db.apply_migrations() == (3, 4, 5, 6, 7, 8)
    assert db.apply_migrations() == ()


def test_failed_identity_read_reports_persistence_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import sqlite3

    from job_automation.jobs.domain.models import JobSourceKey
    from job_automation.shared.errors import PersistenceError

    db = SQLiteDatabase(tmp_path / "application.db")
    db.apply_migrations()
    repo = SQLiteJobRepository(db)

    def fail_connection() -> sqlite3.Connection:
        raise sqlite3.OperationalError("synthetic failure")

    monkeypatch.setattr(db, "connect", fail_connection)
    with pytest.raises(PersistenceError, match="sqlite:transaction_failed"):
        repo.identity_candidates((JobSourceKey(provider="indeed", provider_job_id="id"),), ())


def test_terminal_fingerprint_blocks_ambiguous_checkpoint_atomically(tmp_path: Path) -> None:
    import hashlib
    from datetime import UTC, datetime

    from job_automation.jobs.domain.models import (
        Job,
        JobAlias,
        JobDescription,
        JobLocation,
        JobPostingFacts,
        JobSourceKey,
        TerminalJobRecord,
    )
    from job_automation.jobs.domain.policies import fingerprint
    from job_automation.jobs.ports import JobSearchResultEntry, JobSearchRun, QueuedJob

    db = SQLiteDatabase(tmp_path / "application.db")
    db.apply_migrations()
    payload = JobPreferencesPayload(
        schema_version=1,
        targets=(SearchTarget(title="Engineer"),),
        scopes=(SearchScope(country_code="CA", work_mode="remote"),),
    )
    facts = JobPostingFacts(
        title="Engineer",
        company="Example",
        location=JobLocation(country_code="CA", region="ON", city="Toronto"),
        remote_country_codes=("CA",),
    )
    fp = fingerprint(facts)
    assert fp is not None
    old_key = JobSourceKey(provider="linkedin", provider_job_id="old")
    history = TerminalJobRecord(
        status="SKIPPED", source=old_key, fingerprint=fp, recorded_at=datetime(2026, 1, 1, tzinfo=UTC)
    )
    with db.transaction() as con:
        con.execute(
            "INSERT INTO candidates(candidate_id, schema_version, revision, intake_status, is_active, "
            "payload_json, created_at, updated_at) VALUES (?, 2, 0, 'draft', 1, '{}', 'now', 'now')",
            ("c",),
        )
        con.execute(
            "INSERT INTO jobs(job_id, revision, fingerprint, canonical_provider, canonical_provider_job_id, "
            "posting_json, terminal_json, terminal_fingerprint) VALUES (?, 1, ?, ?, ?, ?, ?, ?)",
            (
                "old",
                fp.model_dump_json(),
                old_key.provider,
                old_key.provider_job_id,
                facts.model_dump_json(),
                history.model_dump_json(),
                fp.model_dump_json(),
            ),
        )
        con.execute(
            "INSERT INTO job_aliases VALUES (?, ?, ?, ?)", ("linkedin", "old", "old", "https://linkedin.com/job/old")
        )
    repo = SQLiteJobRepository(db)
    repo.create_preferences(JobPreferences(preferences_id="p", candidate_id="c", revision=1, payload=payload))
    new_key = JobSourceKey(provider="indeed", provider_job_id="new")
    description = JobDescription(
        source=new_key, text="Example job", sha256=hashlib.sha256(b"Example job").hexdigest(), sanitizer_version=1
    )
    job = Job(
        schema_version=1,
        job_id="new",
        revision=1,
        canonical_source=new_key,
        fingerprint=fp,
        aliases=(JobAlias(source=new_key, url="https://indeed.com/job/new"),),
        posting=facts,
        description=description,
    )
    run = JobSearchRun(
        run_id="run",
        preferences_id="p",
        preferences_revision=1,
        revision=1,
        phase="queueing",
        preparation_contract="contract",
        coverage_json="[]",
        expected_queue_count=1,
    )
    entry = JobSearchResultEntry(
        run_id="run",
        preferences_id="p",
        preferences_revision=1,
        job_id="new",
        job_revision=1,
        queue_position=1,
        extraction_status="pending",
    )
    with pytest.raises(StaleRevisionError, match="terminal_identity_ambiguous"):
        repo.begin_run(run, (QueuedJob(job=job, entry=entry),))
    assert repo.current_run("p") is None
    assert repo.identity_candidates((), (fp,))[0].terminal == history


def test_terminal_history_triggers_block_clear_replace_delete_and_identity_change(
    tmp_path: Path,
) -> None:
    import sqlite3
    from datetime import UTC, datetime

    from job_automation.jobs.domain.models import JobSourceKey, TerminalJobRecord

    db = SQLiteDatabase(tmp_path / "application.db")
    db.apply_migrations()
    key = JobSourceKey(provider="indeed", provider_job_id="t")
    history = TerminalJobRecord(status="SKIPPED", source=key, recorded_at=datetime(2026, 1, 1, tzinfo=UTC))
    replacement = history.model_copy(update={"status": "APPLIED"})
    with db.transaction() as con:
        con.execute(
            "INSERT INTO jobs(job_id, revision, canonical_provider, canonical_provider_job_id, "
            "posting_json, terminal_json) VALUES ('t', 1, 'indeed', 't', '{}', ?)",
            (history.model_dump_json(),),
        )
    connection = db.connect()
    try:
        connection.execute("BEGIN IMMEDIATE")
        for statement, parameters in (
            ("UPDATE jobs SET terminal_json = NULL WHERE job_id = 't'", ()),
            ("UPDATE jobs SET terminal_json = ? WHERE job_id = 't'", (replacement.model_dump_json(),)),
            ("UPDATE jobs SET canonical_provider = 'linkedin' WHERE job_id = 't'", ()),
            ("DELETE FROM jobs WHERE job_id = 't'", ()),
        ):
            with pytest.raises(sqlite3.IntegrityError, match="terminal"):
                connection.execute(statement, parameters)
    finally:
        connection.close()
    with db.transaction() as con:
        con.execute("UPDATE jobs SET description_json = NULL, requirements_json = NULL WHERE job_id = 't'")
        row = con.execute("SELECT terminal_json FROM jobs WHERE job_id = 't'").fetchone()
    assert row is not None and row["terminal_json"] is not None
