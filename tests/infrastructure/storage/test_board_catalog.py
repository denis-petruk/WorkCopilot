"""The board catalog: a 404 disables a board for good; other failures only record what happened."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from job_automation.infrastructure.storage.board_catalog import BOARD_SLUG, SQLiteBoardCatalog, shipped_boards
from job_automation.jobs.ports import BoardListing
from tests.unit.jobs.builders import database

_AT = datetime(2026, 1, 2, tzinfo=UTC)


def test_record_and_reseed_never_reenable_a_disabled_board(tmp_path: Path) -> None:
    db = database(tmp_path)
    catalog = SQLiteBoardCatalog(db)
    assert catalog.seed(["zeta", "alpha", "mu", "alpha"]) == 3
    catalog.record(
        [
            BoardListing(slug="zeta", status="unavailable", http_status=404),
            BoardListing(slug="alpha", status="exhausted_supported_search", http_status=200, jobs=12),
            BoardListing(slug="mu", status="rate_limited", http_status=429),
        ],
        _AT,
    )
    assert catalog.seed(["zeta", "alpha", "gamma"]) == 1
    assert catalog.active() == ("alpha", "gamma", "mu")
    with db.transaction(write=False) as con:
        rows = {r["slug"]: tuple(r)[1:] for r in con.execute(
            "SELECT slug, status, listed_at, job_count, last_error FROM board_catalog"
        )}
    assert rows["alpha"] == ("active", _AT.isoformat(), 12, None)
    assert rows["mu"] == ("active", _AT.isoformat(), 0, "rate_limited:429")
    assert rows["zeta"][0] == "disabled"


def test_shipped_seed_is_valid() -> None:
    slugs = shipped_boards()
    assert len(slugs) >= 230 and all(BOARD_SLUG.fullmatch(slug) for slug in slugs)
