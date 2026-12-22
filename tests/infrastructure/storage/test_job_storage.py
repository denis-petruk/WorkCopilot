"""Migrations upgrade any earlier database atomically; stored job history cannot be rewritten."""

from __future__ import annotations

from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path

import pytest

import job_automation.infrastructure.storage.sqlite as storage_module
from job_automation.infrastructure.storage.job_repo import SQLiteJobRepository
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.jobs.domain.models import JobLocation, JobPostingFacts, JobSourceKey, TerminalJobRecord
from job_automation.jobs.domain.policies import fingerprint
from job_automation.shared.errors import PersistenceError
from tests.unit.jobs.builders import database


def test_a_failed_upgrade_leaves_the_earlier_database_and_a_rerun_completes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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
    with pytest.raises(PersistenceError):
        db.apply_migrations()
    with db.transaction(write=False) as con:
        assert con.execute("SELECT count(*) FROM schema_migrations").fetchone()[0] == 2
        assert con.execute("SELECT name FROM sqlite_master WHERE name='job_preferences'").fetchone() is None
    monkeypatch.undo()
    assert db.apply_migrations() == (3, 4, 5, 6, 7, 8)
    assert db.apply_migrations() == ()


def test_stored_terminal_job_is_found_and_cannot_be_cleared_or_rewritten(tmp_path: Path) -> None:
    db = database(tmp_path)
    facts = JobPostingFacts(
        title="Engineer", company="Example", remote_country_codes=("CA",),
        location=JobLocation(country_code="CA", region="ON", city="Toronto"),
    )
    fp = fingerprint(facts)
    assert fp is not None
    key = JobSourceKey(provider="linkedin", provider_job_id="old")  # a row from before LinkedIn was dropped
    history = TerminalJobRecord(
        status="SKIPPED", source=key, fingerprint=fp, recorded_at=datetime(2026, 1, 1, tzinfo=UTC)
    )
    with db.transaction() as con:
        con.execute(
            "INSERT INTO jobs(job_id, revision, fingerprint, canonical_provider, canonical_provider_job_id, "
            "posting_json, terminal_json, terminal_fingerprint) VALUES ('old', 1, ?, 'linkedin', 'old', ?, ?, ?)",
            (fp.model_dump_json(), facts.model_dump_json(), history.model_dump_json(), fp.model_dump_json()),
        )
        con.execute("INSERT INTO job_aliases VALUES ('linkedin', 'old', 'old', 'https://linkedin.com/job/old')")
    repo = SQLiteJobRepository(db)
    assert repo.identity_candidates((), (fp,))[0].terminal == history
    assert repo.identity_candidates((key,), ())[0].aliases[0].source == key
    replacement = history.model_copy(update={"status": "APPLIED"}).model_dump_json()
    for statement in (
        "UPDATE jobs SET terminal_json = NULL",
        f"UPDATE jobs SET terminal_json = '{replacement}'",
        "UPDATE jobs SET canonical_provider = 'indeed'",
        "DELETE FROM jobs",
    ):
        with pytest.raises(PersistenceError), db.transaction() as con:
            con.execute(statement)
    assert repo.identity_candidates((key,), ())[0].terminal == history
