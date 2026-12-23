"""The one active profile in SQLite; each save is a new revision."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime

from job_automation.candidate.domain.models import Candidate
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.shared.errors import CandidateInvariantError, SingleActiveCandidateError, StaleRevisionError

_COLUMNS = {"candidate_id", "revision", "schema_version", "intake_status", "master_artifact_id", "confirmed_at"}
_SCHEMA = 3


def _active_row(connection: sqlite3.Connection) -> sqlite3.Row | None:
    row: sqlite3.Row | None = connection.execute("SELECT * FROM candidates WHERE is_active = 1").fetchone()
    return row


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
            return _active_row(connection)

    def get_active_candidate(self) -> Candidate | None:
        row = self._row()
        return None if row is None else _load(row)

    def has_outdated_profile(self) -> bool:
        """A profile is here that cannot be read."""
        row = self._row()
        return row is not None and _load(row) is None

    def save(self, candidate: Candidate, *, expected_revision: int | None) -> Candidate:
        """Write the next revision of the one profile; refused when the stored one has changed since it was read."""
        if candidate.revision != (expected_revision or 0):
            raise StaleRevisionError("candidate:stale_review_revision")
        updated = candidate.model_copy(update={"revision": candidate.revision + 1})
        stamp = datetime.now(UTC).isoformat()
        values = (
            updated.schema_version, updated.intake_status, updated.master_artifact_id,
            updated.model_dump_json(exclude=_COLUMNS), stamp,
            updated.confirmed_at.isoformat() if updated.confirmed_at is not None else None,
            updated.revision, updated.candidate_id,
        )  # fmt: skip
        with self._database.transaction() as connection:
            if expected_revision is None:
                old = _active_row(connection)
                if old is not None:
                    if _load(old) is not None:
                        raise SingleActiveCandidateError("candidate:already_active")
                    # kept on disk; the newly uploaded one takes its place
                    connection.execute("UPDATE candidates SET is_active = 0 WHERE is_active = 1")
                connection.execute(
                    "INSERT INTO candidates (schema_version, intake_status, master_artifact_id, payload_json, "
                    "updated_at, confirmed_at, revision, candidate_id, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (*values, stamp),
                )
            elif connection.execute(
                "UPDATE candidates SET schema_version = ?, intake_status = ?, master_artifact_id = ?, "
                "payload_json = ?, updated_at = ?, confirmed_at = ?, revision = ? "
                "WHERE candidate_id = ? AND revision = ? AND is_active = 1",
                (*values, expected_revision),
            ).rowcount != 1:
                raise StaleRevisionError("candidate:stale_revision")
        return updated
