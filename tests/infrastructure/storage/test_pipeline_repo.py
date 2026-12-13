"""Insert-only pipeline outcome history (S11-02)."""

from __future__ import annotations

from pathlib import Path

from job_automation.infrastructure.storage.pipeline_repo import SQLitePipelineRepository
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase


def _repo(tmp_path: Path) -> SQLitePipelineRepository:
    database = SQLiteDatabase(tmp_path / "application.db")
    database.apply_migrations()
    return SQLitePipelineRepository(database)


def test_record_then_seen_returns_outcome(tmp_path: Path) -> None:  # S11-02
    repo = _repo(tmp_path)
    repo.record("fp-1", "https://jobs.example.test/1", "skipped", "jd_not_found", "run-1")
    assert repo.seen(["fp-1", "fp-unknown"]) == {"fp-1": "skipped"}
    assert repo.seen(["fp-unknown"]) == {}
    assert repo.seen([]) == {}


def test_first_final_outcome_wins(tmp_path: Path) -> None:  # S11-02
    repo = _repo(tmp_path)
    repo.record("fp-1", None, "tailored", None, "run-1")
    repo.record("fp-1", None, "skipped", "duplicate", "run-2")
    assert repo.seen(["fp-1"]) == {"fp-1": "tailored"}


def test_history_rows_cannot_be_deleted(tmp_path: Path) -> None:  # S11-02
    import pytest

    from job_automation.shared.errors import PersistenceError

    database = SQLiteDatabase(tmp_path / "application.db")
    database.apply_migrations()
    SQLitePipelineRepository(database).record("fp-1", None, "skipped", "duplicate", "run-1")
    with pytest.raises(PersistenceError), database.transaction() as connection:
        connection.execute("DELETE FROM pipeline_postings")
