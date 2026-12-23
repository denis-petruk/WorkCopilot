"""SQLite Candidate CAS and artifact/review updates in the same transaction."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from typing import cast

from pydantic import TypeAdapter, ValidationError

from job_automation.candidate.domain.intake import IntakeReviewState, PendingArtifact
from job_automation.candidate.domain.models import Candidate, IntakeGap
from job_automation.candidate.domain.review import build_review_readiness_snapshot, validate_review_state
from job_automation.candidate.ports import ArtifactStorePort
from job_automation.forms.ports import ProfileWriteError
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.shared.errors import (
    CandidateInvariantError,
    CandidateNotReadyError,
    DomainError,
    PersistenceError,
    SchemaVersionMismatchError,
    SingleActiveCandidateError,
    StaleRevisionError,
)

_CANDIDATE_COLUMNS = {
    "candidate_id", "revision", "schema_version", "intake_status", "master_artifact_id", "confirmed_at",
}
_GAPS = TypeAdapter(tuple[IntakeGap, ...])
_SCHEMA = 3
_OUTDATED = (1, 2)  # an older format is left as it is and not read; the owner uploads the résumé again
_RETIRED_KEYS = ("cleared_fields", "deleted_entity_keys", "typed_ids")  # saved by earlier builds, no longer used
_UNREFERENCED_PENDING = """
    status = 'pending_import'
    AND NOT EXISTS (SELECT 1 FROM candidates WHERE master_artifact_id = artifacts.artifact_id)
    AND NOT EXISTS (SELECT 1 FROM intake_reviews WHERE artifact_id = artifacts.artifact_id)
"""


def _payload(row: sqlite3.Row) -> dict[str, object]:
    try:
        payload: object = json.loads(row["payload_json"])
    except (TypeError, ValueError):
        raise PersistenceError("candidate:invalid_persisted_payload") from None
    if not isinstance(payload, dict):
        raise PersistenceError("candidate:invalid_persisted_payload")
    return {key: value for key, value in cast(dict[str, object], payload).items() if key not in _RETIRED_KEYS}


def _review_payload(row: sqlite3.Row | None) -> dict[str, object] | None:
    if row is None:
        return None
    try:
        return {
            "base_revision": row["base_revision"],
            "upfront_facts_reviewed": bool(row["upfront_facts_reviewed"]),
            "gaps": json.loads(row["gaps_json"]),
        }
    except (TypeError, ValueError):
        raise PersistenceError("candidate:invalid_persisted_review") from None


def _require_known_schema(version: object) -> None:
    if isinstance(version, bool) or version != _SCHEMA:
        raise SchemaVersionMismatchError("candidate:unsupported_schema_version")


def _load_state(connection: sqlite3.Connection, row: sqlite3.Row) -> tuple[Candidate, IntakeReviewState | None]:
    _require_known_schema(row["schema_version"])
    review_row = connection.execute(
        "SELECT * FROM intake_reviews WHERE candidate_id = ?", (row["candidate_id"],)
    ).fetchone()
    if review_row is not None and (
        review_row["base_revision"] != row["revision"] or review_row["artifact_id"] != row["master_artifact_id"]
    ):
        raise PersistenceError("candidate:persisted_review_mismatch")
    payload: dict[str, object] = {
        **_payload(row),
        **{column: row[column] for column in _CANDIDATE_COLUMNS},
    }
    try:
        candidate = Candidate.model_validate(payload)
        stored = _review_payload(review_row)
        review = None if stored is None else IntakeReviewState.model_validate(stored)
        if review is not None:
            validate_review_state(candidate, review)
        return candidate, review
    except (CandidateInvariantError, ValidationError, ValueError, TypeError):
        raise PersistenceError("candidate:invalid_persisted_payload") from None


def _active_row(connection: sqlite3.Connection) -> sqlite3.Row | None:
    row: sqlite3.Row | None = connection.execute("SELECT * FROM candidates WHERE is_active = 1").fetchone()
    return row


def _require_current(
    old: sqlite3.Row | None, candidate: Candidate, review: IntakeReviewState, expected_revision: int | None
) -> None:
    """The write is based on what is stored now."""
    if old is not None:
        _require_known_schema(old["schema_version"])
    if expected_revision is None:
        if old is not None:
            raise SingleActiveCandidateError("candidate:already_active")
    elif old is None or old["candidate_id"] != candidate.candidate_id or old["revision"] != expected_revision:
        raise StaleRevisionError("candidate:stale_revision")
    revision = expected_revision or 0
    if candidate.revision != revision or review.base_revision != revision:
        raise StaleRevisionError("candidate:stale_review_revision")


def _require_ready(
    connection: sqlite3.Connection,
    old: sqlite3.Row | None,
    candidate: Candidate,
    review: IntakeReviewState,
    *,
    master: str | None,
    now: datetime,
    allow_confirm: bool,
) -> None:
    """A ready profile needs an imported résumé and the owner's confirmation of exactly what was saved."""
    if master is None or old is None or old["intake_status"] == "draft":
        raise CandidateNotReadyError("candidate:review_incomplete")
    if old["intake_status"] != "in_review":
        candidate.confirm_ready(now, review_state=build_review_readiness_snapshot(candidate, review))
        return
    if not allow_confirm or candidate.confirmed_at is None:
        raise CandidateNotReadyError("candidate:explicit_confirmation_required")
    prior, prior_review = _load_state(connection, old)
    confirmed = prior.confirm_ready(
        candidate.confirmed_at, review_state=build_review_readiness_snapshot(prior, prior_review)
    )
    if confirmed != candidate or prior_review != review:
        raise CandidateNotReadyError("candidate:confirmation_state_mismatch")


def _promote_artifact(
    connection: sqlite3.Connection, candidate_id: str, artifact_id: str, prior_artifact: str | None, stamp: str
) -> None:
    cursor = connection.execute(
        "UPDATE artifacts SET status = 'active', candidate_id = ?, updated_at = ? "
        "WHERE artifact_id = ? AND status = 'pending_import'",
        (candidate_id, stamp, artifact_id),
    )
    if cursor.rowcount != 1:
        raise PersistenceError("artifact:pending_reservation_missing")
    if prior_artifact is not None:
        connection.execute(
            "UPDATE artifacts SET status = 'superseded', updated_at = ? WHERE artifact_id = ?",
            (stamp, prior_artifact),
        )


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


def _write_review(
    connection: sqlite3.Connection, candidate: Candidate, review: IntakeReviewState, stamp: str
) -> None:
    connection.execute(
        "INSERT INTO intake_reviews (candidate_id, base_revision, artifact_id, upfront_facts_reviewed, "
        "gaps_json, ambiguities_json, conflicts_json, updated_at) VALUES (?, ?, ?, ?, ?, '[]', '[]', ?) "
        "ON CONFLICT(candidate_id) DO UPDATE SET base_revision = excluded.base_revision, "
        "artifact_id = excluded.artifact_id, upfront_facts_reviewed = excluded.upfront_facts_reviewed, "
        "gaps_json = excluded.gaps_json, updated_at = excluded.updated_at",
        (
            candidate.candidate_id,
            candidate.revision,
            candidate.master_artifact_id,
            review.upfront_facts_reviewed,
            _GAPS.dump_json(review.gaps),
            stamp,
        ),
    )


class SQLiteCandidateRepository:
    def __init__(
        self, database: SQLiteDatabase, *, grace_seconds: int = 3600, expected_active: tuple[str, int] | None = None
    ) -> None:
        self._expected_active = expected_active
        self._database = database
        self._grace_seconds = grace_seconds

    def get_active_candidate(self) -> tuple[Candidate, IntakeReviewState | None] | None:
        with self._database.transaction(write=False) as connection:
            row = _active_row(connection)
            if self._expected_active is not None and (
                row is None or (row["candidate_id"], row["revision"]) != self._expected_active
            ):
                raise StaleRevisionError("start:candidate_changed")
            if row is None or row["schema_version"] in _OUTDATED:
                return None
            return _load_state(connection, row)

    def has_outdated_profile(self) -> bool:
        """A profile an older version saved is here; it is not read."""
        with self._database.transaction(write=False) as connection:
            row = _active_row(connection)
            return row is not None and row["schema_version"] in _OUTDATED

    def get_artifact_sha256(self, artifact_id: str) -> str | None:
        with self._database.transaction(write=False) as connection:
            row = connection.execute(
                "SELECT sha256 FROM artifacts WHERE artifact_id = ? AND status = 'active'", (artifact_id,)
            ).fetchone()
            return str(row["sha256"]) if row is not None else None

    def reserve_pending_artifact(self, artifact: PendingArtifact) -> None:
        if artifact.created_at.utcoffset() is None:
            raise CandidateInvariantError("artifact:timezone_required")
        stamp = artifact.created_at.astimezone(UTC).isoformat()
        with self._database.transaction() as connection:
            connection.execute(
                "INSERT INTO artifacts (artifact_id, kind, status, media_type, original_filename, "
                "sha256, byte_size, rel_path, created_at, updated_at) "
                "VALUES (?, 'master_resume', 'pending_import', ?, ?, ?, ?, ?, ?, ?)",
                (
                    artifact.artifact_id,
                    artifact.media_type,
                    artifact.original_filename.replace("\\", "/").rsplit("/", 1)[-1],
                    artifact.sha256,
                    artifact.byte_size,
                    artifact.rel_path,
                    stamp,
                    stamp,
                ),
            )

    def delete_pending_artifact(self, artifact_id: str) -> None:
        with self._database.transaction() as connection:
            connection.execute(
                f"DELETE FROM artifacts WHERE artifact_id = ? AND {_UNREFERENCED_PENDING}", (artifact_id,)
            )

    def upsert_upfront_candidate(
        self, candidate: Candidate, review: IntakeReviewState, *, expected_revision: int | None
    ) -> Candidate:
        return self._save(candidate, review, expected_revision=expected_revision, now=datetime.now(UTC))

    def commit_intake_result(
        self,
        *,
        candidate: Candidate,
        review: IntakeReviewState,
        promote_artifact_id: str | None,
        expected_revision: int | None,
        now: datetime,
    ) -> Candidate:
        return self._save(
            candidate, review, expected_revision=expected_revision, now=now, promote_artifact_id=promote_artifact_id
        )

    def save_review_update(
        self, *, candidate: Candidate, review: IntakeReviewState, expected_revision: int
    ) -> Candidate:
        return self._save(
            candidate, review, expected_revision=expected_revision, now=datetime.now(UTC), allow_confirm=True
        )

    def _save(
        self,
        candidate: Candidate,
        review: IntakeReviewState,
        *,
        expected_revision: int | None,
        now: datetime,
        promote_artifact_id: str | None = None,
        allow_confirm: bool = False,
    ) -> Candidate:
        with self._database.transaction() as connection:
            old = _active_row(connection)
            if old is not None and old["schema_version"] in _OUTDATED and expected_revision is None:
                # kept on disk; the newly uploaded one takes its place
                connection.execute("UPDATE candidates SET is_active = 0 WHERE candidate_id = ?", (old["candidate_id"],))
                old = None
            _require_current(old, candidate, review, expected_revision)
            validate_review_state(candidate, review)

            prior_artifact = old["master_artifact_id"] if old is not None else None
            master = promote_artifact_id if promote_artifact_id is not None else prior_artifact
            if candidate.master_artifact_id not in (prior_artifact, master):
                raise CandidateInvariantError("candidate:inconsistent_artifact")
            if promote_artifact_id is not None and candidate.intake_status == "draft":
                raise CandidateInvariantError("candidate:import_requires_review")
            if candidate.intake_status == "ready":
                _require_ready(
                    connection, old, candidate, review, master=master, now=now, allow_confirm=allow_confirm
                )

            stamp = now.isoformat()
            if promote_artifact_id is not None:
                _promote_artifact(connection, candidate.candidate_id, promote_artifact_id, prior_artifact, stamp)
            updated = candidate.model_copy(
                update={"revision": candidate.revision + 1, "master_artifact_id": master}
            )
            _write_candidate(connection, updated, expected_revision, stamp)
            _write_review(connection, updated, review, stamp)
            return updated

    def reconcile_orphan_artifacts(self, store: ArtifactStorePort, *, now: datetime) -> int:
        with store.import_lock() as acquired:
            if not acquired:
                return 0
            removed = 0
            with self._database.transaction() as connection:
                pending = connection.execute(
                    f"SELECT artifact_id, rel_path, created_at FROM artifacts WHERE {_UNREFERENCED_PENDING}"
                ).fetchall()
                for row in pending:
                    age = now - datetime.fromisoformat(row["created_at"])
                    if age.total_seconds() > self._grace_seconds:
                        store.delete_staged_or_orphan(row["artifact_id"], row["rel_path"])
                        connection.execute(
                            f"DELETE FROM artifacts WHERE artifact_id = ? AND {_UNREFERENCED_PENDING}",
                            (row["artifact_id"],),
                        )
                        removed += 1

            with self._database.transaction(write=False) as connection:
                removed += store.cleanup_orphan_files(
                    is_referenced=lambda _, path: connection.execute(
                        "SELECT 1 FROM artifacts WHERE rel_path = ?", (path,)
                    ).fetchone() is not None,
                    now=now,
                )
            return removed


class CandidateProfileWriter:
    """ProfileWriter over the candidate repository: pronouns are written only while unset, through the save path."""

    def __init__(self, repo: SQLiteCandidateRepository) -> None:
        self._repo = repo

    def save_pronouns(self, pronouns: str) -> None:
        try:
            state = self._repo.get_active_candidate()
            if state is None:
                raise ProfileWriteError("profile:no_active_candidate")
            candidate, review = state
            if review is None:
                raise ProfileWriteError("profile:no_review_state")
            profile = candidate.application_profile
            if profile.pronouns is not None:
                return
            updated = candidate.model_copy(
                update={"application_profile": profile.model_copy(update={"pronouns": pronouns})}
            )
            self._repo.save_review_update(candidate=updated, review=review, expected_revision=candidate.revision)
        except DomainError as error:
            raise ProfileWriteError("profile:save_failed") from error
