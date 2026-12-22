from __future__ import annotations

from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path

import pytest

import job_automation.infrastructure.storage.sqlite as storage_module
from job_automation.infrastructure.storage.board_catalog import BOARD_SLUG, SQLiteBoardCatalog, shipped_boards
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.jobs.ports import BoardListing
from job_automation.shared.errors import PersistenceError

_AT = datetime(2026, 1, 2, tzinfo=UTC)


@pytest.fixture
def catalog(tmp_path: Path) -> SQLiteBoardCatalog:
    db = SQLiteDatabase(tmp_path / "application.db")
    db.apply_migrations()
    return SQLiteBoardCatalog(db)


def test_migration_0007_applies_after_0006(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = SQLiteDatabase(tmp_path / "application.db")
    migrations = storage_module._MIGRATIONS
    monkeypatch.setattr(storage_module, "_MIGRATIONS", migrations[:6])
    assert db.apply_migrations() == (1, 2, 3, 4, 5, 6)
    monkeypatch.undo()
    assert db.apply_migrations() == (7, 8)
    with db.transaction() as con:
        con.execute("INSERT INTO board_catalog (slug, added_at) VALUES ('synthetic-board', 'now')")
        row = con.execute("SELECT status, job_count FROM board_catalog").fetchone()
        assert (row["status"], row["job_count"]) == ("active", None)
    for bad in (
        "INSERT INTO board_catalog (slug, added_at) VALUES ('', 'now')",
        "INSERT INTO board_catalog (slug, status, added_at) VALUES ('b', 'paused', 'now')",
        "INSERT INTO board_catalog (slug, job_count, added_at) VALUES ('c', -1, 'now')",
    ):
        with pytest.raises(PersistenceError), db.transaction() as con:
            con.execute(bad)


def test_reseed_never_reenables_disabled_board(catalog: SQLiteBoardCatalog) -> None:
    assert catalog.seed(["alpha-synthetic", "beta-synthetic", "alpha-synthetic"]) == 2
    catalog.record([BoardListing(slug="alpha-synthetic", status="unavailable", http_status=404)], _AT)
    assert catalog.seed(["alpha-synthetic", "beta-synthetic", "gamma-synthetic"]) == 1
    assert catalog.active() == ("beta-synthetic", "gamma-synthetic")


def test_record_404_disables_board_and_active_skips_it(catalog: SQLiteBoardCatalog) -> None:
    catalog.seed(["zeta-synthetic", "alpha-synthetic", "mu-synthetic"])
    catalog.record(
        [
            BoardListing(slug="zeta-synthetic", status="unavailable", http_status=404),
            BoardListing(slug="alpha-synthetic", status="exhausted_supported_search", http_status=200, jobs=12),
            BoardListing(slug="mu-synthetic", status="rate_limited", http_status=429),
        ],
        _AT,
    )
    assert catalog.active() == ("alpha-synthetic", "mu-synthetic")
    with catalog._database.transaction(write=False) as con:
        rows = {r["slug"]: tuple(r)[1:] for r in con.execute(
            "SELECT slug, status, listed_at, job_count, last_error FROM board_catalog"
        )}
    assert rows["alpha-synthetic"] == ("active", _AT.isoformat(), 12, None)
    assert rows["mu-synthetic"] == ("active", _AT.isoformat(), 0, "rate_limited:429")
    assert rows["zeta-synthetic"][0] == "disabled"


def test_shipped_seed_is_valid() -> None:
    slugs = shipped_boards()
    text = files("job_automation.infrastructure.search").joinpath("greenhouse_boards.txt").read_text()
    lines = [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]
    assert len(slugs) >= 230
    assert len(lines) == len(set(lines)) == len(slugs)
    assert all(BOARD_SLUG.fullmatch(slug) for slug in slugs)
