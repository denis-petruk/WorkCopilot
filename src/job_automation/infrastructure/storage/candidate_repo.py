"""The one active profile in SQLite; each save is a new revision."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from typing import cast

from pydantic import ValidationError

from job_automation.candidate.domain.models import Candidate
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.shared.errors import (
    CandidateInvariantError,
    PersistenceError,
    SchemaVersionMismatchError,
    SingleActiveCandidateError,
    StaleRevisionError,
)

_CANDIDATE_COLUMNS = {
    "candidate_id", "revision", "schema_version", "intake_status", "master_artifact_id", "confirmed_at",
}
_SCHEMA = 3
_OUTDATED = (1, 2)  # an older format is left as it is and not read; the owner uploads the résumé again
_RETIRED_KEYS = ("cleared_fields", "deleted_entity_keys", "typed_ids")  # saved by earlier builds, no longer used


def _payload(row: sqlite3.Row) -> dict[str, object]:
    try:
        payload: object = json.loads(row["payload_json"])
    except (TypeError, ValueError):
        raise PersistenceError("candidate:invalid_persisted_payload") from None
    if not isinstance(payload, dict):
        raise PersistenceError("candidate:invalid_persisted_payload")
    return {key: value for key, value in cast(dict[str, object], payload).items() if key not in _RETIRED_KEYS}


def _require_known_schema(version: object) -> None:
    if isinstance(version, bool) or version != _SCHEMA:
        raise SchemaVersionMismatchError("candidate:unsupported_schema_version")


def _load(row: sqlite3.Row) -> Candidate:
    _require_known_schema(row["schema_version"])
    try:
        return Candidate.model_validate({**_payload(row), **{column: row[column] for column in _CANDIDATE_COLUMNS}})
    except (CandidateInvariantError, ValidationError, ValueError, TypeError):
        raise PersistenceError("candidate:invalid_persisted_payload") from None


def _active_row(connection: sqlite3.Connection) -> sqlite3.Row | None:
    row: sqlite3.Row | None = connection.execute("SELECT * FROM candidates WHERE is_active = 1").fetchone()
    return row


def _require_current(old: sqlite3.Row | None, candidate: Candidate, expected_revision: int | None) -> None:
    """The write is based on what is stored now."""
    if old is not None:
        _require_known_schema(old["schema_version"])
    if expected_revision is None:
        if old is not None:
            raise SingleActiveCandidateError("candidate:already_active")
    elif old is None or old["candidate_id"] != candidate.candidate_id or old["revision"] != expected_revision:
        raise StaleRevisionError("candidate:stale_revision")
    if candidate.revision != (expected_revision or 0):
        raise StaleRevisionError("candidate:stale_review_revision")


def _write_candidate(
    connection: sqlite3.Connection, updated: Candidate, expected_revision: int | None, stamp: str
) -> None:
    values = (
        updated.schema_version,
        updated.intake_status,
        updated.master_artifact_id,
        updated.model_dump_json(exclude=_CANDIDATE_COLUMNS),
        stamp,
        updated.confirmed_at.isoformat() if updated.confirmed_at is not None else None,
    )
    if expected_revision is None:
        connection.execute(
            "INSERT INTO candidates (schema_version, intake_status, master_artifact_id, "
            "payload_json, updated_at, confirmed_at, revision, candidate_id, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (*values, updated.revision, updated.candidate_id, stamp),
        )
        return
    cursor = connection.execute(
        "UPDATE candidates SET schema_version = ?, intake_status = ?, master_artifact_id = ?, "
        "payload_json = ?, updated_at = ?, confirmed_at = ?, "
        "revision = revision + 1 WHERE candidate_id = ? AND revision = ?",
        (*values, updated.candidate_id, expected_revision),
    )
    if cursor.rowcount != 1:
        raise StaleRevisionError("candidate:stale_revision")


class SQLiteCandidateRepository:
    def __init__(self, database: SQLiteDatabase) -> None:
        self._database = database

    def get_active_candidate(self) -> Candidate | None:
        with self._database.transaction(write=False) as connection:
            row = _active_row(connection)
        return None if row is None or row["schema_version"] in _OUTDATED else _load(row)

    def has_outdated_profile(self) -> bool:
        """A profile an older version saved is here; it is not read."""
        with self._database.transaction(write=False) as connection:
            row = _active_row(connection)
        return row is not None and row["schema_version"] in _OUTDATED

    def save(self, candidate: Candidate, *, expected_revision: int | None) -> Candidate:
        """Write the next revision of the one profile; refused when the stored one has changed since it was read."""
        with self._database.transaction() as connection:
            old = _active_row(connection)
            if old is not None and old["schema_version"] in _OUTDATED and expected_revision is None:
                # kept on disk; the newly uploaded one takes its place
                connection.execute("UPDATE candidates SET is_active = 0 WHERE candidate_id = ?", (old["candidate_id"],))
                old = None
            _require_current(old, candidate, expected_revision)
            updated = candidate.model_copy(update={"revision": candidate.revision + 1})
            _write_candidate(connection, updated, expected_revision, datetime.now(UTC).isoformat())
        return updated
