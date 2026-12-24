"""The one active profile in SQLite; each save is a new revision."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime

from job_automation.candidate.domain.models import Candidate
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.shared.errors import CandidateInvariantError

_COLUMNS = ("candidate_id", "revision", "schema_version", "intake_status", "master_artifact_id", "confirmed_at")
_SCHEMA = 3


def _load(row: sqlite3.Row) -> Candidate | None:
    """None for a profile this version cannot read: it stays on disk and the résumé is uploaded again."""
    if row["schema_version"] != _SCHEMA:
        return None
    try:
        return Candidate.model_validate(
            {**json.loads(row["payload_json"]), **{column: row[column] for column in _COLUMNS}}
        )
    except (CandidateInvariantError, ValueError, TypeError):
        return None


class SQLiteCandidateRepository:
    def __init__(self, database: SQLiteDatabase) -> None:
        self._database = database

    def _row(self) -> sqlite3.Row | None:
        with self._database.transaction(write=False) as connection:
            row: sqlite3.Row | None = connection.execute("SELECT * FROM candidates WHERE is_active = 1").fetchone()
            return row

    def get_active_candidate(self) -> Candidate | None:
        row = self._row()
        return None if row is None else _load(row)

    def has_outdated_profile(self) -> bool:
        """A profile is here that cannot be read."""
        row = self._row()
        return row is not None and _load(row) is None

    def save(self, candidate: Candidate) -> Candidate:
        """Write the next revision. A profile with another id is kept on disk and no longer used."""
        saved = candidate.model_copy(update={"revision": candidate.revision + 1})
        stamp = datetime.now(UTC).isoformat()
        row = {**saved.model_dump(mode="json", include=set(_COLUMNS)), "is_active": 1, "updated_at": stamp,
               "payload_json": saved.model_dump_json(exclude=set(_COLUMNS))}
        changed = ", ".join(f"{column} = excluded.{column}" for column in row)
        with self._database.transaction() as connection:
            connection.execute(
                "UPDATE candidates SET is_active = 0 WHERE candidate_id != ?", (candidate.candidate_id,)
            )
            connection.execute(
                f"INSERT INTO candidates ({', '.join(row)}, created_at) "  # noqa: S608 - fixed column names
                f"VALUES ({', '.join('?' * len(row))}, ?) ON CONFLICT (candidate_id) DO UPDATE SET {changed}",
                (*row.values(), stamp),
            )
        return saved
