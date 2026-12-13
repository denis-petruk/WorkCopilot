"""Append-only posting outcomes, read rule, dual write and submit ledger (S12, S31-05, A20/D22)."""

from __future__ import annotations

from pathlib import Path

import pytest

from job_automation.infrastructure.storage.outcome_repo import SQLiteOutcomeStore, SQLiteSubmitLedger
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.orchestration.run_edges import DocRef, OutcomeRecord, VersionStamp
from job_automation.shared.errors import PersistenceError


def _database(tmp_path: Path) -> SQLiteDatabase:
    database = SQLiteDatabase(tmp_path / "application.db")
    database.apply_migrations()
    return database


def _stamp(matcher: str = "m1") -> VersionStamp:
    return VersionStamp(extractor="e1", matcher=matcher, catalog_rev="c1", profile_rev="p1")


def _row(outcome: str, reason: str | None = None, documents: tuple[DocRef, ...] = ()) -> OutcomeRecord:
    return OutcomeRecord(
        outcome=outcome,
        reason=reason,
        detail=None,
        stamp=_stamp(),
        documents=documents,
        artifact_dir=None,
    )


def test_migration_0006_additive(tmp_path: Path) -> None:  # S31-05
    database = _database(tmp_path)
    with database.transaction(write=False) as connection:
        tables = {row["name"] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        outcome_columns = {row["name"] for row in connection.execute("PRAGMA table_info(posting_outcomes)")}
        pipeline_columns = [row["name"] for row in connection.execute("PRAGMA table_info(pipeline_postings)")]
    assert {"posting_outcomes", "submit_attempts", "pipeline_postings"} <= tables
    assert {"run_id", "posting_key", "outcome", "reason", "documents_json", "created_at"} <= outcome_columns
    assert pipeline_columns == ["fingerprint", "apply_key", "outcome", "reason", "run_id", "recorded_at"]


def test_outcome_store_read_rule(tmp_path: Path) -> None:  # S31-05
    database = _database(tmp_path)
    store = SQLiteOutcomeStore(database, applied_identity=lambda key: key == "applied-identity")
    store.record("run-1", "gate-parked", _row("parked", "DOCS:flag"))
    store.record("run-1", "applied-once", _row("applied"))
    store.record("run-2", "applied-once", _row("parked", "later"))
    store.record("run-2", "latest", _row("skipped", "form:skipped:x"))
    store.record("run-3", "latest", _row("failed", "boom"))
    with database.transaction() as connection:
        connection.execute(
            "INSERT INTO pipeline_postings VALUES (?, ?, ?, ?, ?, ?)",
            ("legacy-tailored", None, "tailored", None, "run-0", "2026-01-01T00:00:00+00:00"),
        )
        connection.execute(
            "INSERT INTO pipeline_postings VALUES (?, ?, ?, ?, ?, ?)",
            ("legacy-skip", None, "skipped", "duplicate", "run-0", "2026-01-01T00:00:00+00:00"),
        )
        connection.execute(
            "INSERT INTO pipeline_postings VALUES (?, ?, ?, ?, ?, ?)",
            ("applied-identity", None, "skipped", "duplicate", "run-0", "2026-01-01T00:00:00+00:00"),
        )
    latest = store.latest()
    assert latest["legacy-tailored"].outcome == "parked"
    assert latest["legacy-tailored"].stamp is None
    assert latest["legacy-skip"].outcome == "skipped"
    assert latest["legacy-skip"].stamp is None
    assert latest["gate-parked"].outcome == "parked"
    assert latest["applied-once"].outcome == "applied"
    assert latest["applied-identity"].outcome == "applied"
    assert latest["latest"].outcome == "failed"
    assert latest["latest"].retries == 1
    parked = {record.job_key: record for record in store.parked()}
    assert sorted(parked) == ["gate-parked", "legacy-tailored"]
    assert parked["gate-parked"].resumable is False
    assert parked["legacy-tailored"].resumable is False


def test_record_idempotent(tmp_path: Path) -> None:  # A20/D22
    database = _database(tmp_path)
    store = SQLiteOutcomeStore(database, applied_identity=lambda key: False)
    store.record("run-1", "posting-1", _row("parked", "DOCS:flag"))
    store.record("run-1", "posting-1", _row("parked", "DOCS:flag"))
    with database.transaction(write=False) as connection:
        count = connection.execute("SELECT COUNT(*) AS n FROM posting_outcomes").fetchone()["n"]
        first = connection.execute("SELECT COUNT(*) AS n FROM pipeline_postings").fetchone()["n"]
    assert count == 1
    assert first == 1


def test_submit_ledger_reserve_once(tmp_path: Path) -> None:  # A20/D22
    database = _database(tmp_path)
    ledger = SQLiteSubmitLedger(database)
    assert ledger.reserve("idem-1", "run-1", "posting-1") is True
    assert ledger.reserve("idem-1", "run-1", "posting-1") is False
    assert ledger.reserve("idem-2", "run-1", "posting-2") is True  # P3-F5: one attempt per posting, not per key
    with database.transaction(write=False) as connection:
        count = connection.execute("SELECT COUNT(*) AS n FROM submit_attempts").fetchone()["n"]
    assert count == 2


def _counts(database: SQLiteDatabase) -> tuple[int, int]:
    with database.transaction(write=False) as connection:
        new = connection.execute("SELECT COUNT(*) AS n FROM posting_outcomes").fetchone()["n"]
        legacy = connection.execute("SELECT COUNT(*) AS n FROM pipeline_postings").fetchone()["n"]
    return new, legacy


def test_invalid_outcome_raises_and_writes_nothing(tmp_path: Path) -> None:  # P3-F1
    database = _database(tmp_path)
    store = SQLiteOutcomeStore(database, applied_identity=lambda key: False)
    with pytest.raises(PersistenceError):
        store.record("r1", "x", _row("tailored"))
    assert _counts(database) == (0, 0)
    store.record("r1", "y", _row("parked", "DOCS:flag"))
    store.record("r1", "y", _row("parked", "DOCS:flag"))  # the UNIQUE conflict is still ignored
    assert _counts(database) == (1, 1)


def test_submit_attempt_is_per_posting_across_runs(tmp_path: Path) -> None:  # P3-F5
    database = _database(tmp_path)
    ledger = SQLiteSubmitLedger(database)
    assert ledger.reserve("idem-a", "run-A", "posting-1") is True
    assert ledger.reserve("idem-b", "run-B", "posting-1") is False  # crash after reserve: a new run must not click
    assert ledger.reserve("idem-c", "run-B", "posting-2") is True
