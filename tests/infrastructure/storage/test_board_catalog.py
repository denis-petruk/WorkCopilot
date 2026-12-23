"""The board catalog: a disabled board stays disabled."""

from __future__ import annotations

from pathlib import Path

from job_automation.infrastructure.storage.board_catalog import (
    BOARD_SLUG,
    active_boards,
    disable_board,
    shipped_boards,
)
from tests.unit.jobs.builders import database


def test_reseeding_never_reenables_a_disabled_board(tmp_path: Path) -> None:
    db = database(tmp_path)
    assert active_boards(db, ["zeta", "alpha", "mu", "alpha"]) == ("alpha", "mu", "zeta")
    disable_board(db, "zeta")
    assert active_boards(db, ["zeta", "alpha", "gamma"]) == ("alpha", "gamma", "mu")


def test_shipped_seed_is_valid() -> None:
    slugs = shipped_boards()
    assert len(slugs) >= 230 and all(BOARD_SLUG.fullmatch(slug) for slug in slugs)
