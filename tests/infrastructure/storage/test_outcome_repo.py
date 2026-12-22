"""Append-only posting outcomes, read rule, dual write and submit ledger (S12, S31-05, A20/D22)."""

from __future__ import annotations

from pathlib import Path

import pytest

from job_automation.infrastructure.storage.outcome_repo import SQLiteOutcomeStore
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
        connection.executemany(
            "INSERT INTO pipeline_postings VALUES (?, NULL, ?, ?, 'run-0', '2026-01-01T00:00:00+00:00')",
            [
                ("legacy-tailored", "tailored", None),
                ("legacy-skip", "skipped", "duplicate"),
                ("applied-identity", "skipped", "duplicate"),
            ],
        )
    latest = store.latest()
    assert {key: record.outcome for key, record in latest.items()} == {
        "legacy-tailored": "parked",
        "legacy-skip": "skipped",
        "gate-parked": "parked",
        "applied-once": "applied",
        "applied-identity": "applied",
        "latest": "failed",
    }
    assert latest["legacy-tailored"].stamp is None and latest["legacy-skip"].stamp is None
    assert latest["latest"].retries == 1
    parked = {record.job_key: record.resumable for record in store.parked()}
    assert parked == {"gate-parked": False, "legacy-tailored": False}


def _counts(database: SQLiteDatabase) -> tuple[int, int]:
    with database.transaction(write=False) as connection:
        new = connection.execute("SELECT COUNT(*) AS n FROM posting_outcomes").fetchone()["n"]
        legacy = connection.execute("SELECT COUNT(*) AS n FROM pipeline_postings").fetchone()["n"]
    return new, legacy


def test_invalid_outcome_writes_nothing_and_a_repeat_is_ignored(tmp_path: Path) -> None:  # P3-F1, A20/D22
    database = _database(tmp_path)
    store = SQLiteOutcomeStore(database, applied_identity=lambda key: False)
    with pytest.raises(PersistenceError):
        store.record("r1", "x", _row("tailored"))
    assert _counts(database) == (0, 0)
    store.record("r1", "y", _row("parked", "DOCS:flag"))
    store.record("r1", "y", _row("parked", "DOCS:flag"))  # the UNIQUE conflict is still ignored
    assert _counts(database) == (1, 1)
