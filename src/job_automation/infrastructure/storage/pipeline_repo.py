"""Insert-only history of final pipeline outcomes per posting fingerprint."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime

from job_automation.infrastructure.storage.sqlite import SQLiteDatabase


class SQLitePipelineRepository:
    def __init__(self, database: SQLiteDatabase) -> None:
        self._database = database

    def seen(self, fingerprints: Sequence[str]) -> dict[str, str]:
        if not fingerprints:
            return {}
        marks = ",".join("?" * len(fingerprints))
        with self._database.transaction(write=False) as connection:
            rows = connection.execute(
                f"SELECT fingerprint, outcome FROM pipeline_postings WHERE fingerprint IN ({marks})",
                tuple(fingerprints),
            )
            return {row["fingerprint"]: row["outcome"] for row in rows}

    def record(self, fingerprint: str, apply_key: str | None, outcome: str, reason: str | None, run_id: str) -> None:
        """First final outcome wins; a later record for the same fingerprint is ignored."""
        with self._database.transaction() as connection:
            connection.execute(
                "INSERT OR IGNORE INTO pipeline_postings VALUES (?, ?, ?, ?, ?, ?)",
                (fingerprint, apply_key, outcome, reason, run_id, datetime.now(UTC).isoformat()),
            )
