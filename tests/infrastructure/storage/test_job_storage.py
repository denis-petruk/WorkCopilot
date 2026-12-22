from __future__ import annotations

from pathlib import Path

import pytest

from job_automation.infrastructure.storage.job_repo import SQLiteJobRepository
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase


def test_migrations_apply_once(tmp_path: Path) -> None:
    db = SQLiteDatabase(tmp_path / "application.db")
    assert db.apply_migrations() == (1, 2, 3, 4, 5, 6, 7, 8)
    assert db.apply_migrations() == ()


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


def test_stored_terminal_job_is_found_by_fingerprint(tmp_path: Path) -> None:
    from datetime import UTC, datetime

    from job_automation.jobs.domain.models import (
        JobLocation,
        JobPostingFacts,
        JobSourceKey,
        TerminalJobRecord,
    )
    from job_automation.jobs.domain.policies import fingerprint

    db = SQLiteDatabase(tmp_path / "application.db")
    db.apply_migrations()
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
    assert SQLiteJobRepository(db).identity_candidates((), (fp,))[0].terminal == history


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
