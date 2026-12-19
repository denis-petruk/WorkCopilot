"""Greenhouse board catalog: a shipped slug seed and per-board listing state in SQLite."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import UTC, datetime
from importlib.resources import files

from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.jobs.ports import BoardListing

BOARD_SLUG = re.compile(r"^[A-Za-z0-9_-]{1,100}$")
_SEED_PACKAGE = "job_automation.infrastructure.search"
_SEED_FILE = "greenhouse_boards.txt"


def shipped_boards() -> tuple[str, ...]:
    """Slugs of the packaged seed in file order, deduped; ``#`` and blank lines are skipped."""
    text = files(_SEED_PACKAGE).joinpath(_SEED_FILE).read_text(encoding="utf-8")
    slugs: dict[str, None] = {}
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if not BOARD_SLUG.fullmatch(line):
            raise ValueError(f"board_catalog:invalid_seed_line:{number}")
        slugs[line] = None
    return tuple(slugs)


class SQLiteBoardCatalog:
    """Board catalog rows; a seed never re-enables a disabled board."""

    def __init__(self, database: SQLiteDatabase) -> None:
        self._database = database

    def seed(self, slugs: Sequence[str]) -> int:
        """Insert unknown slugs as active; return how many were added."""
        now = datetime.now(UTC).isoformat()
        with self._database.transaction() as connection:
            before = connection.total_changes
            connection.executemany(
                "INSERT OR IGNORE INTO board_catalog (slug, added_at) VALUES (?, ?)",
                [(slug, now) for slug in dict.fromkeys(slugs)],
            )
            return connection.total_changes - before

    def active(self) -> tuple[str, ...]:
        with self._database.transaction(write=False) as connection:
            rows = connection.execute(
                "SELECT slug FROM board_catalog WHERE status = 'active' ORDER BY slug"
            ).fetchall()
        return tuple(row["slug"] for row in rows)

    def record(self, listings: Sequence[BoardListing], at: datetime) -> None:
        """Store each listing outcome; a 404 board becomes ``disabled``."""
        stamp = at.isoformat()
        with self._database.transaction() as connection:
            for listing in listings:
                failed = listing.status not in {"exhausted_supported_search", "coverage_unknown"}
                connection.execute(
                    "UPDATE board_catalog SET status = CASE WHEN ? THEN 'disabled' ELSE status END, "
                    "listed_at = ?, job_count = ?, last_error = ? WHERE slug = ?",
                    (
                        listing.http_status == 404,
                        stamp,
                        listing.jobs,
                        f"{listing.status}:{listing.http_status}" if failed else None,
                        listing.slug,
                    ),
                )
