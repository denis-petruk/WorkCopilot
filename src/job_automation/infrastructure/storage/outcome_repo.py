"""Append-only posting outcomes, their read rule, and the submit ledger (S12, D14, D16, D22, A20).

Reads: any ``applied`` row or a terminal APPLIED identity gives ``applied``; otherwise the latest row by ``id``;
otherwise the legacy ``pipeline_postings`` row (``tailored`` -> ``parked``, skip reason -> ``skipped`` without stamp).
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import cast

from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.jobs.domain.policies import PostingPrint
from job_automation.orchestration.run_edges import DocRef, OutcomeRecord, ParkedRecord, SeenRecord, VersionStamp


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _stamp(row: sqlite3.Row) -> VersionStamp | None:
    values = (row["extractor_version"], row["matcher_version"], row["catalog_rev"], row["profile_rev"])
    if any(value is None for value in values):
        return None
    return VersionStamp(extractor=values[0], matcher=values[1], catalog_rev=values[2], profile_rev=values[3])


REOPENED = "reopened"  # a ``failed`` row the owner wrote: the posting is offered again
_ATTEMPTS = "attempts="  # a failed row's detail carries its attempt count (the UNIQUE rule keeps one row per run)


def _attempts(detail: str | None) -> int:
    if detail is not None and detail.startswith(_ATTEMPTS) and detail[len(_ATTEMPTS) :].isdigit():
        return int(detail[len(_ATTEMPTS) :])
    return 1


def _documents(row: sqlite3.Row) -> tuple[DocRef, ...]:
    if row["documents_json"] is None:
        return ()
    return tuple(cast(list[DocRef], json.loads(row["documents_json"])))


def read_latest(database: SQLiteDatabase, applied_identity: Callable[[str], bool]) -> Mapping[str, SeenRecord]:
    """The latest outcome per posting for a run that records nothing (the search filter of a bounded run)."""
    return SQLiteOutcomeStore(database, applied_identity).latest()


class SQLiteOutcomeStore:
    """OutcomeStore over ``posting_outcomes``; ``applied_identity`` reports a terminal APPLIED identity per key."""

    def __init__(
        self,
        database: SQLiteDatabase,
        applied_identity: Callable[[str], bool],
        employer_of: Callable[[str], str] = lambda key: "",
    ) -> None:
        self._database = database
        self._applied_identity = applied_identity
        self._employer_of = employer_of  # the recorded posting's company, looked up by key for the parked list

    def latest(self) -> Mapping[str, SeenRecord]:
        with self._database.transaction(write=False) as connection:
            rows = connection.execute(
                "SELECT id, posting_key, outcome, reason, extractor_version, matcher_version, catalog_rev, "
                "profile_rev, documents_json, detail FROM posting_outcomes ORDER BY id"
            ).fetchall()
            legacy = connection.execute("SELECT fingerprint, outcome, reason FROM pipeline_postings").fetchall()
        by_key: dict[str, list[sqlite3.Row]] = {}
        for row in rows:
            by_key.setdefault(row["posting_key"], []).append(row)
        result: dict[str, SeenRecord] = {}
        for key, key_rows in by_key.items():
            result[key] = self._from_rows(key, key_rows)
        for legacy_row in legacy:
            key = legacy_row["fingerprint"]
            if key not in result:
                result[key] = self._from_legacy(key, legacy_row)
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
        now = _now()
        detail = row.detail
        with self._database.transaction() as connection:
            if (seen := row.seen_as) is not None:
                connection.execute(
                    "INSERT OR REPLACE INTO posting_prints VALUES (?, ?, ?, ?, ?, ?)",
                    (key, seen.company, seen.title, seen.location, row.url, json.dumps(seen.sketch)),
                )
            if row.outcome == "failed":  # every failed attempt counts, also within one run (D13): re-insert as newest
                old = connection.execute(
                    "SELECT detail FROM posting_outcomes WHERE run_id = ? AND posting_key = ? AND outcome = 'failed'",
                    (run_id, key),
                ).fetchone()
                attempts = _attempts(old["detail"]) + 1 if old is not None else 1
                connection.execute(
                    "DELETE FROM posting_outcomes WHERE run_id = ? AND posting_key = ? AND outcome = 'failed'",
                    (run_id, key),
                )
                detail = f"{_ATTEMPTS}{attempts}"
            elif row.outcome == "parked":  # a later park of the same run (e.g. SUBMIT_UNCONFIRMED) is the newest row
                connection.execute(
                    "DELETE FROM posting_outcomes WHERE run_id = ? AND posting_key = ? AND outcome = 'parked'",
                    (run_id, key),
                )
            connection.execute(
                "INSERT INTO posting_outcomes (run_id, posting_key, outcome, reason, detail, "
                "extractor_version, matcher_version, catalog_rev, profile_rev, documents_json, artifact_dir, "
                "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (run_id, posting_key, outcome) DO NOTHING",  # only the UNIQUE conflict; CHECK raises
                (
                    run_id,
                    key,
                    row.outcome,
                    row.reason,
                    detail,
                    stamp.extractor if stamp else None,
                    stamp.matcher if stamp else None,
                    stamp.catalog_rev if stamp else None,
                    stamp.profile_rev if stamp else None,
                    json.dumps(list(row.documents), sort_keys=True),
                    row.artifact_dir,
                    now,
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

    def parked(self) -> Sequence[ParkedRecord]:
        return [
            ParkedRecord(
                job_key=key,
                reason=seen.reason,
                resumable=bool(seen.docs),
                documents=seen.docs,
                employer=self._employer_of(key),
            )
            for key, seen in sorted(self.latest().items(), key=lambda item: item[0])
            if seen.outcome == "parked"
        ]

    def _from_rows(self, key: str, rows: list[sqlite3.Row]) -> SeenRecord:
        retries = sum(  # neither a board outage nor the owner reopening the posting uses up its retries
            _attempts(row["detail"])
            for row in rows
            if row["outcome"] == "failed" and row["reason"] not in ("jd_unavailable", REOPENED)
        )
        applied_rows = [row for row in rows if row["outcome"] == "applied"]
        if applied_rows or self._applied_identity(key):
            if applied_rows:
                applied = applied_rows[-1]
                return SeenRecord("applied", applied["reason"], _stamp(applied), retries, _documents(applied))
            return SeenRecord("applied", None, None, retries, ())
        latest = rows[-1]
        return SeenRecord(latest["outcome"], latest["reason"], _stamp(latest), retries, _documents(latest))

    def _from_legacy(self, key: str, row: sqlite3.Row) -> SeenRecord:
        if self._applied_identity(key):
            return SeenRecord("applied", None, None, 0, ())
        if row["outcome"] == "tailored":
            return SeenRecord("parked", None, None, 0, ())
        if row["outcome"] == "skipped":
            return SeenRecord("skipped", row["reason"], None, 0, ())
        return SeenRecord(row["outcome"], row["reason"], None, 0, ())
