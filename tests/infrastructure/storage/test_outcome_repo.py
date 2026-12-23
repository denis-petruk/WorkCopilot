"""Append-only posting outcomes and their read rule."""

from __future__ import annotations

from pathlib import Path

import pytest

from job_automation.infrastructure.storage.outcome_repo import SQLiteOutcomeStore
from job_automation.orchestration.run_edges import OutcomeRecord, VersionStamp
from job_automation.shared.errors import PersistenceError
from tests.unit.jobs.builders import database


def _row(outcome: str, reason: str = "") -> OutcomeRecord:
    return OutcomeRecord(outcome=outcome, reason=reason, stamp=VersionStamp("e1", "p1"), artifact_dir="")


def test_outcome_store_read_rule(tmp_path: Path) -> None:
    db = database(tmp_path)
    store = SQLiteOutcomeStore(db)
    store.record("run-1", "gate-parked", _row("parked", "DOCS:flag"))
    store.record("run-1", "applied-once", _row("applied"))
    store.record("run-2", "applied-once", _row("parked", "later"))
    store.record("run-2", "latest", _row("skipped", "form:skipped:x"))
    store.record("run-3", "latest", _row("failed", "boom"))
    latest = store.latest()
    assert {key: record.outcome for key, record in latest.items()} == {
        "gate-parked": "parked",
        "applied-once": "applied",  # once applied, always applied
        "latest": "failed",
    }
    assert latest["latest"].stamp == VersionStamp("e1", "p1")


def test_an_invalid_outcome_writes_nothing(tmp_path: Path) -> None:
    db = database(tmp_path)
    store = SQLiteOutcomeStore(db)
    with pytest.raises(PersistenceError):
        store.record("r1", "x", _row("tailored"))
    assert store.latest() == {}
    store.record("r1", "y", _row("parked", "DOCS:flag"))
    store.record("r1", "y", _row("parked", "DOCS:flag"))  # a repeat is ignored
    assert [seen.outcome for seen in store.latest().values()] == ["parked"]
