"""Append-only posting outcomes, their read rule, and the submit ledger (S12, D14, D16, D22, A20).

Reads: any ``applied`` row or a terminal APPLIED identity gives ``applied``; otherwise the latest row by ``id``;
otherwise the legacy ``pipeline_postings`` row (``tailored`` -> ``parked``, skip reason -> ``skipped`` without stamp).
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Mapping
from datetime import UTC, datetime

from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.jobs.domain.policies import PostingPrint
from job_automation.orchestration.run_edges import OutcomeRecord, SeenRecord, VersionStamp


def _stamp(row: sqlite3.Row) -> VersionStamp | None:
    values = (row["extractor_version"], row["matcher_version"], row["catalog_rev"], row["profile_rev"])
    if any(value is None for value in values):
        return None
    return VersionStamp(extractor=values[0], matcher=values[1], catalog_rev=values[2], profile_rev=values[3])


class SQLiteOutcomeStore:
    """OutcomeStore over ``posting_outcomes``; ``applied_identity`` reports a terminal APPLIED identity per key."""

    def __init__(self, database: SQLiteDatabase, applied_identity: Callable[[str], bool]) -> None:
        self._database = database
        self._applied_identity = applied_identity

    def latest(self) -> Mapping[str, SeenRecord]:
        with self._database.transaction(write=False) as connection:
            rows = connection.execute(
                "SELECT id, posting_key, outcome, reason, extractor_version, matcher_version, catalog_rev, "
                "profile_rev FROM posting_outcomes ORDER BY id"
            ).fetchall()
            legacy = connection.execute("SELECT fingerprint, outcome, reason FROM pipeline_postings").fetchall()
        by_key: dict[str, list[sqlite3.Row]] = {}
        for row in rows:
            by_key.setdefault(row["posting_key"], []).append(row)
        result = {key: self._from_rows(key, key_rows) for key, key_rows in by_key.items()}
        for old in legacy:
            if old["fingerprint"] not in result:
                result[old["fingerprint"]] = self._from_legacy(old["fingerprint"], old)
        return result

    def prints(self) -> dict[str, tuple[PostingPrint, str]]:
        """What each recorded posting was, and its link, independent of the run folders."""
        with self._database.transaction(write=False) as connection:
            rows = connection.execute("SELECT * FROM posting_prints").fetchall()
        return {
            row["posting_key"]: (
                PostingPrint(row["company"], row["title"], row["location"], tuple(json.loads(row["sketch"]))),
                row["url"],
            )
            for row in rows
        }

    def record(self, run_id: str, key: str, row: OutcomeRecord) -> None:
        """Append one outcome (idempotent on run, key, outcome) and dual-write the first outcome of the key."""
        stamp = row.stamp
        now = datetime.now(UTC).isoformat()
        with self._database.transaction() as connection:
            if (seen := row.seen_as) is not None:
                connection.execute(
                    "INSERT OR REPLACE INTO posting_prints VALUES (?, ?, ?, ?, ?, ?)",
                    (key, seen.company, seen.title, seen.location, row.url, json.dumps(seen.sketch)),
                )
            if row.outcome in ("failed", "parked"):  # a repeated one replaces its row, so it is the newest
                connection.execute(
                    "DELETE FROM posting_outcomes WHERE run_id = ? AND posting_key = ? AND outcome = ?",
                    (run_id, key, row.outcome),
                )
            connection.execute(
                "INSERT INTO posting_outcomes (run_id, posting_key, outcome, reason, detail, "
                "extractor_version, matcher_version, catalog_rev, profile_rev, artifact_dir, "
                "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (run_id, posting_key, outcome) DO NOTHING",  # only the UNIQUE conflict; CHECK raises
                (
                    run_id, key, row.outcome, row.reason, row.detail,
                    stamp.extractor if stamp else None, stamp.matcher if stamp else None,
                    stamp.catalog_rev if stamp else None, stamp.profile_rev if stamp else None,
                    row.artifact_dir, now,
                ),
            )
            connection.execute(
                "INSERT OR IGNORE INTO pipeline_postings VALUES (?, ?, ?, ?, ?, ?)",
                (key, None, row.outcome, row.reason, run_id, now),
            )

    def applied_since(self, since: datetime) -> int:
        """Postings recorded as applied at or after ``since``: the daily cap, also across restarts."""
        with self._database.transaction(write=False) as connection:
            row = connection.execute(
                "SELECT COUNT(DISTINCT posting_key) FROM posting_outcomes WHERE outcome = 'applied' "
                "AND created_at >= ?",
                (since.astimezone(UTC).isoformat(),),
            ).fetchone()
        return int(row[0])

    def _from_rows(self, key: str, rows: list[sqlite3.Row]) -> SeenRecord:
        applied = [row for row in rows if row["outcome"] == "applied"]
        if not applied and self._applied_identity(key):
            return SeenRecord("applied", None, None)
        row = (applied or rows)[-1]
        return SeenRecord(row["outcome"], row["reason"], _stamp(row))

    def _from_legacy(self, key: str, row: sqlite3.Row) -> SeenRecord:
        if self._applied_identity(key):
            return SeenRecord("applied", None, None)
        if row["outcome"] == "tailored":  # its form may have been open: the owner has it, so it is not offered
            return SeenRecord("parked", None, None)
        return SeenRecord(row["outcome"], row["reason"], None)
