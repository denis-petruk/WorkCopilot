"""Append-only posting outcomes, their read rule and the legacy dual write."""

from __future__ import annotations

from pathlib import Path

import pytest

from job_automation.infrastructure.storage.outcome_repo import SQLiteOutcomeStore
from job_automation.infrastructure.storage.pipeline_repo import SQLitePipelineRepository
from job_automation.orchestration.run_edges import OutcomeRecord, VersionStamp
from job_automation.shared.errors import PersistenceError
from tests.unit.jobs.builders import database


def _row(outcome: str, reason: str | None = None) -> OutcomeRecord:
    stamp = VersionStamp(extractor="e1", matcher="m1", catalog_rev="c1", profile_rev="p1")
    return OutcomeRecord(outcome=outcome, reason=reason, detail=None, stamp=stamp, documents=(), artifact_dir=None)


def test_outcome_store_read_rule(tmp_path: Path) -> None:
    db = database(tmp_path)
    store = SQLiteOutcomeStore(db, applied_identity=lambda key: key == "applied-identity")
    store.record("run-1", "gate-parked", _row("parked", "DOCS:flag"))
    store.record("run-1", "applied-once", _row("applied"))
    store.record("run-2", "applied-once", _row("parked", "later"))
    store.record("run-2", "latest", _row("skipped", "form:skipped:x"))
    store.record("run-3", "latest", _row("failed", "boom"))
    legacy = SQLitePipelineRepository(db)
    for key, outcome in (("legacy-tailored", "tailored"), ("legacy-skip", "skipped"), ("applied-identity", "skipped")):
        legacy.record(key, None, outcome, None, "run-0")
    latest = store.latest()
    assert {key: record.outcome for key, record in latest.items()} == {
        "legacy-tailored": "parked",
        "legacy-skip": "skipped",
        "gate-parked": "parked",
        "applied-once": "applied",  # once applied, always applied
        "applied-identity": "applied",
        "latest": "failed",
    }
    assert latest["legacy-tailored"].stamp is None and latest["latest"].retries == 1
    assert {record.job_key for record in store.parked()} == {"gate-parked", "legacy-tailored"}


def test_invalid_outcome_writes_nothing_and_the_first_legacy_outcome_wins(tmp_path: Path) -> None:
    db = database(tmp_path)
    store, legacy = SQLiteOutcomeStore(db, applied_identity=lambda key: False), SQLitePipelineRepository(db)
    with pytest.raises(PersistenceError):
        store.record("r1", "x", _row("tailored"))
    assert store.latest() == {} and legacy.seen(["x"]) == {} and legacy.seen([]) == {}
    store.record("r1", "y", _row("parked", "DOCS:flag"))
    store.record("r1", "y", _row("parked", "DOCS:flag"))  # a repeat is ignored
    legacy.record("y", None, "skipped", "duplicate", "r2")
    assert legacy.seen(["y", "unknown"]) == {"y": "parked"}
    with pytest.raises(PersistenceError), db.transaction() as connection:
        connection.execute("DELETE FROM pipeline_postings")  # history rows cannot be deleted
