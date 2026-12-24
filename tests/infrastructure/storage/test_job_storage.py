"""Migrations upgrade any earlier database atomically."""

from __future__ import annotations

from importlib.resources import files
from pathlib import Path

import pytest

import job_automation.infrastructure.storage.sqlite as storage_module
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.shared.errors import PersistenceError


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
    assert db.apply_migrations() == (3, 4, 5, 6, 7, 8, 9)
    assert db.apply_migrations() == ()
