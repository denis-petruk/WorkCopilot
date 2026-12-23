"""Append-only posting outcomes. Once applied means applied; otherwise the latest row counts."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from datetime import UTC, datetime

from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.jobs.domain.policies import PostingPrint
from job_automation.orchestration.run_edges import OutcomeRecord, SeenRecord, VersionStamp


def _seen(row: sqlite3.Row) -> SeenRecord:
    return SeenRecord(row["outcome"], row["reason"], VersionStamp(row["extractor_version"], row["profile_rev"]))


class SQLiteOutcomeStore:
    def __init__(self, database: SQLiteDatabase) -> None:
        self._database = database

    def latest(self) -> Mapping[str, SeenRecord]:
        with self._database.transaction(write=False) as connection:
            rows = connection.execute(
                "SELECT * FROM posting_outcomes ORDER BY outcome = 'applied', id"  # the last one of a key wins
            ).fetchall()
        return {row["posting_key"]: _seen(row) for row in rows}

    def prints(self) -> dict[str, PostingPrint]:
        """What each recorded posting was, independent of the run folders."""
        with self._database.transaction(write=False) as connection:
            rows = connection.execute("SELECT * FROM posting_prints").fetchall()
        return {
            row["posting_key"]: PostingPrint(row["company"], row["title"], tuple(json.loads(row["sketch"])))
            for row in rows
        }

    def record(self, run_id: str, key: str, row: OutcomeRecord) -> None:
        """Append one outcome; the same one again in a run replaces its row, so it is the newest."""
        with self._database.transaction() as connection:
            if (seen := row.seen_as) is not None:
                connection.execute(
                    "INSERT OR REPLACE INTO posting_prints VALUES (?, ?, ?, '', ?, ?)",
                    (key, seen.company, seen.title, row.url, json.dumps(seen.sketch)),
                )
            connection.execute(
                "INSERT OR REPLACE INTO posting_outcomes (run_id, posting_key, outcome, reason, extractor_version, "
                "profile_rev, artifact_dir, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (run_id, key, row.outcome, row.reason, row.stamp.extractor, row.stamp.profile_rev, row.artifact_dir,
                 datetime.now(UTC).isoformat()),
            )  # fmt: skip

    def applied_since(self, since: datetime) -> int:
        """Postings recorded as applied at or after ``since``: the daily cap, also across restarts."""
        with self._database.transaction(write=False) as connection:
            row = connection.execute(
                "SELECT COUNT(DISTINCT posting_key) FROM posting_outcomes WHERE outcome = 'applied' "
                "AND created_at >= ?",
                (since.astimezone(UTC).isoformat(),),
            ).fetchone()
        return int(row[0])
