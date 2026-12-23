"""Greenhouse board catalog: a shipped slug seed, and the boards that turned out to be gone."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import UTC, datetime
from importlib.resources import files

from job_automation.infrastructure.storage.sqlite import SQLiteDatabase

BOARD_SLUG = re.compile(r"^[A-Za-z0-9_-]{1,100}$")


def shipped_boards() -> tuple[str, ...]:
    """Slugs of the packaged seed in file order; ``#`` and blank lines are skipped."""
    text = files("job_automation.infrastructure.search").joinpath("greenhouse_boards.txt").read_text("utf-8")
    lines = (line.strip() for line in text.splitlines())
    return tuple(dict.fromkeys(line for line in lines if BOARD_SLUG.fullmatch(line)))


def active_boards(database: SQLiteDatabase, shipped: Sequence[str]) -> tuple[str, ...]:
    """Every board to read; adding the shipped ones again never re-enables a disabled board."""
    now = datetime.now(UTC).isoformat()
    with database.transaction() as connection:
        connection.executemany(
            "INSERT OR IGNORE INTO board_catalog (slug, added_at) VALUES (?, ?)", [(slug, now) for slug in shipped]
        )
        rows = connection.execute("SELECT slug FROM board_catalog WHERE status = 'active' ORDER BY slug").fetchall()
    return tuple(row["slug"] for row in rows)


def disable_board(database: SQLiteDatabase, slug: str) -> None:
    """A board that answered 404 is not asked again."""
    with database.transaction() as connection:
        connection.execute("UPDATE board_catalog SET status = 'disabled' WHERE slug = ?", (slug,))
