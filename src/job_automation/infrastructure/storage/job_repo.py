"""SQLite-backed job preferences and durable search checkpoints."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime

from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.jobs.domain.models import (
    Job,
    JobAlias,
    JobFingerprint,
    JobPreferences,
    JobPreferencesPayload,
    JobSourceKey,
    TerminalJobRecord,
)
from job_automation.jobs.ports import (
    JobPreferencesNotFound,
    JobSearchResultEntry,
    JobSearchRun,
    QueuedJob,
    RunPhase,
    SearchResumeUnavailable,
)
from job_automation.shared.errors import CandidateNotFoundError, PersistenceError, StaleRevisionError


def _now() -> str:
    return datetime.now(UTC).isoformat()


# One authoritative actionability rule: a pending row is actionable only while
# its job is nonterminal and still at the revision the queue checkpoint observed.
_ACTIONABLE_PENDING = (
    "SELECT 1 FROM job_search_results r JOIN jobs j ON j.job_id = r.job_id "
    "WHERE r.run_id = ? AND r.extraction_status = 'pending' AND j.terminal_json IS NULL "
    "AND r.job_revision = j.revision LIMIT 1"
)


def _preferences(row: sqlite3.Row) -> JobPreferences:
    return JobPreferences(
        preferences_id=row["preferences_id"],
        candidate_id=row["candidate_id"],
        revision=row["revision"],
        payload=JobPreferencesPayload.model_validate_json(row["payload_json"]),
    )


def _run(row: sqlite3.Row) -> JobSearchRun:
    return JobSearchRun.model_validate(dict(row) | {"is_current": None}, extra="ignore")


class SQLiteJobRepository:
    def __init__(self, database: SQLiteDatabase) -> None:
        self.database = database

    def active_candidate_id(self) -> str | None:
        """Read only the active Candidate identity; never its payload."""
        with self.database.transaction(write=False) as con:
            row = con.execute("SELECT candidate_id FROM candidates WHERE is_active = 1").fetchone()
            return str(row["candidate_id"]) if row is not None else None

    def create_preferences(self, preferences: JobPreferences) -> JobPreferences:
        if preferences.revision != 1:
            raise ValueError("preferences:initial_revision")
        with self.database.transaction() as con:
            if (
                con.execute(
                    "SELECT 1 FROM candidates WHERE candidate_id = ? AND is_active = 1", (preferences.candidate_id,)
                ).fetchone()
                is None
            ):
                raise CandidateNotFoundError("preferences:candidate_not_found")
            stamp = _now()
            con.execute(
                "INSERT INTO job_preferences VALUES (?, ?, ?, ?, ?, ?)",
                (
                    preferences.preferences_id,
                    preferences.candidate_id,
                    1,
                    preferences.payload.model_dump_json(),
                    stamp,
                    stamp,
                ),
            )
        return preferences

    def get_preferences(self, preferences_id: str) -> JobPreferences:
        with self.database.transaction(write=False) as con:
            row = con.execute("SELECT * FROM job_preferences WHERE preferences_id = ?", (preferences_id,)).fetchone()
            if row is None:
                raise JobPreferencesNotFound("preferences:not_found")
            return _preferences(row)

    def list_preferences(self, candidate_id: str) -> tuple[JobPreferences, ...]:
        with self.database.transaction(write=False) as con:
            return tuple(
                _preferences(row)
                for row in con.execute(
                    "SELECT * FROM job_preferences WHERE candidate_id = ? ORDER BY preferences_id", (candidate_id,)
                )
            )

    def replace_preferences(
        self, preferences_id: str, expected_revision: int, payload: JobPreferencesPayload
    ) -> JobPreferences:
        with self.database.transaction() as con:
            row = con.execute("SELECT * FROM job_preferences WHERE preferences_id = ?", (preferences_id,)).fetchone()
            if row is None:
                raise JobPreferencesNotFound("preferences:not_found")
            current = _preferences(row)
            if current.revision != expected_revision:
                raise StaleRevisionError("preferences:stale_revision")
            if current.payload == payload:
                return current
            changed = con.execute(
                "UPDATE job_preferences SET payload_json = ?, revision = revision + 1, updated_at = ? "
                "WHERE preferences_id = ? AND revision = ?",
                (payload.model_dump_json(), _now(), preferences_id, expected_revision),
            )
            if changed.rowcount != 1:
                raise StaleRevisionError("preferences:stale_revision")
            con.execute(
                "UPDATE job_search_runs SET is_current = 0 WHERE preferences_id = ? AND is_current = 1",
                (preferences_id,),
            )
            return current.model_copy(update={"payload": payload, "revision": current.revision + 1})

    @staticmethod
    def _current(
        con: sqlite3.Connection, run_id: str, preferences_id: str, preferences_revision: int, run_revision: int
    ) -> sqlite3.Row:
        row = con.execute(
            "SELECT r.* FROM job_search_runs r JOIN job_preferences p ON p.preferences_id = r.preferences_id "
            "WHERE r.run_id = ? AND r.preferences_id = ? AND r.preferences_revision = ? "
            "AND p.revision = ? AND r.revision = ? AND r.is_current = 1",
            (run_id, preferences_id, preferences_revision, preferences_revision, run_revision),
        ).fetchone()
        if row is None:
            raise StaleRevisionError("search:stale_run")
        assert isinstance(row, sqlite3.Row)
        return row

    @staticmethod
    def _assert_nonterminal(con: sqlite3.Connection, job: Job) -> None:
        existing = con.execute("SELECT revision, terminal_json FROM jobs WHERE job_id = ?", (job.job_id,)).fetchone()
        if existing is not None and (existing["terminal_json"] is not None or existing["revision"] != job.revision):
            raise StaleRevisionError("job:stale_or_terminal")
        if job.terminal is not None:
            raise PersistenceError("job:terminal_write_forbidden")
        # A matching terminal fingerprint is unresolved unless it is anchored to a
        # different Indeed vacancy and this observation has its own Indeed anchor.
        if job.fingerprint is not None:
            terminal_rows = con.execute(
                "SELECT terminal_json FROM jobs WHERE terminal_fingerprint = ? AND terminal_json IS NOT NULL",
                (job.fingerprint.model_dump_json(),),
            ).fetchall()
            incoming_indeed = {a.source.provider_job_id for a in job.aliases if a.source.provider == "indeed"}
            terminals = [TerminalJobRecord.model_validate_json(row["terminal_json"]) for row in terminal_rows]
            if terminals and (
                not incoming_indeed
                or any(
                    terminal.source.provider != "indeed" or terminal.source.provider_job_id in incoming_indeed
                    for terminal in terminals
                )
            ):
                raise StaleRevisionError("job:terminal_identity_ambiguous")

    @staticmethod
    def _upsert_job(con: sqlite3.Connection, job: Job) -> None:
        SQLiteJobRepository._assert_nonterminal(con, job)
        existing = con.execute("SELECT * FROM jobs WHERE job_id = ?", (job.job_id,)).fetchone()
        for alias in job.aliases:
            owner = con.execute(
                "SELECT job_id FROM job_aliases WHERE provider = ? AND provider_job_id = ?",
                (alias.source.provider, alias.source.provider_job_id),
            ).fetchone()
            if owner is not None and owner["job_id"] != job.job_id:
                raise PersistenceError("job:alias_collision")
        values = (
            job.revision,
            job.fingerprint.model_dump_json() if job.fingerprint else None,
            job.canonical_source.provider,
            job.canonical_source.provider_job_id,
            job.posting.model_dump_json(),
            job.description.model_dump_json() if job.description else None,
            job.requirements.model_dump_json() if job.requirements else None,
        )
        if existing is None:
            con.execute(
                "INSERT INTO jobs(job_id, revision, fingerprint, canonical_provider, canonical_provider_job_id, "
                "posting_json, description_json, requirements_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (job.job_id, *values),
            )
        else:
            # A content change must invalidate every older membership. The caller
            # supplies the previously observed revision; increment inside the CAS.
            changed = any(
                existing[key] != value
                for key, value in zip(
                    (
                        "fingerprint",
                        "canonical_provider",
                        "canonical_provider_job_id",
                        "posting_json",
                        "description_json",
                        "requirements_json",
                    ),
                    values[1:],
                    strict=True,
                )
            )
            new_revision = job.revision + int(changed)
            con.execute(
                "UPDATE jobs SET revision = ?, fingerprint = ?, canonical_provider = ?, canonical_provider_job_id = ?, "
                "posting_json = ?, description_json = ?, requirements_json = ? WHERE job_id = ? AND revision = ?",
                (new_revision, *values[1:], job.job_id, job.revision),
            )
        for alias in job.aliases:
            con.execute(
                "INSERT INTO job_aliases(provider, provider_job_id, job_id, url) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(provider, provider_job_id) DO UPDATE SET url = excluded.url "
                "WHERE job_aliases.job_id = excluded.job_id",
                (alias.source.provider, alias.source.provider_job_id, job.job_id, alias.url),
            )

    @staticmethod
    def _insert_chunk(con: sqlite3.Connection, run: JobSearchRun, chunk: tuple[QueuedJob, ...]) -> None:
        if len(chunk) > 32:
            raise ValueError("search:chunk_too_large")
        for queued in chunk:
            entry, job = queued.entry, queued.job
            if (
                entry.run_id != run.run_id
                or entry.preferences_id != run.preferences_id
                or entry.preferences_revision != run.preferences_revision
                or entry.job_id != job.job_id
                or entry.job_revision != job.revision
                or job.terminal is not None
            ):
                raise ValueError("search:invalid_queue_entry")
            if entry.extraction_status == "pending" and job.description is None:
                raise ValueError("search:pending_without_description")
            if entry.extraction_status == "ready" and (job.description is None or job.requirements is None):
                raise ValueError("search:ready_without_requirements")
            SQLiteJobRepository._upsert_job(con, job)
            stored_revision = con.execute("SELECT revision FROM jobs WHERE job_id = ?", (job.job_id,)).fetchone()[0]
            con.execute(
                "INSERT INTO job_search_results VALUES (?, ?, ?, ?, ?, ?)",
                (run.run_id, job.job_id, stored_revision, entry.queue_position, entry.extraction_status, entry.reason),
            )

    def begin_run(self, run: JobSearchRun, first_chunk: tuple[QueuedJob, ...]) -> None:
        if run.phase != "queueing" or run.revision != 1:
            raise ValueError("search:invalid_initial_run")
        with self.database.transaction() as con:
            pref = con.execute(
                "SELECT revision FROM job_preferences WHERE preferences_id = ?", (run.preferences_id,)
            ).fetchone()
            if pref is None or pref["revision"] != run.preferences_revision:
                raise StaleRevisionError("search:stale_preferences")
            con.execute(
                "UPDATE job_search_runs SET is_current = 0 WHERE preferences_id = ? AND is_current = 1",
                (run.preferences_id,),
            )
            stamp = _now()
            con.execute(
                "INSERT INTO job_search_runs VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?)",
                (
                    run.run_id,
                    run.preferences_id,
                    run.preferences_revision,
                    run.revision,
                    run.phase,
                    run.preparation_contract,
                    run.coverage_json,
                    run.expected_queue_count,
                    stamp,
                    stamp,
                ),
            )
            self._insert_chunk(con, run, first_chunk)

    def append_chunk(self, run: JobSearchRun, chunk: tuple[QueuedJob, ...]) -> None:
        with self.database.transaction() as con:
            current = self._current(con, run.run_id, run.preferences_id, run.preferences_revision, run.revision)
            if current["phase"] != "queueing":
                raise StaleRevisionError("search:queue_closed")
            self._insert_chunk(con, run, chunk)

    def set_phase(self, run: JobSearchRun, phase: RunPhase) -> None:
        allowed = {
            "queueing": {"preparing", "interrupted_queueing", "complete", "partial"},
            "preparing": {"interrupted_preparing", "complete", "partial"},
            "interrupted_preparing": {"preparing"},
        }
        with self.database.transaction() as con:
            current = self._current(con, run.run_id, run.preferences_id, run.preferences_revision, run.revision)
            if phase not in allowed.get(current["phase"], set()):
                raise ValueError("search:invalid_transition")
            if phase in {"preparing", "complete", "partial"}:
                count, minimum, maximum = con.execute(
                    "SELECT count(*), min(queue_position), max(queue_position) "
                    "FROM job_search_results WHERE run_id = ?",
                    (run.run_id,),
                ).fetchone()
                expected = current["expected_queue_count"]
                if count != expected or (count and (minimum != 1 or maximum != expected)):
                    raise StaleRevisionError("search:incomplete_queue")
            if phase in {"complete", "partial"} and con.execute(
                _ACTIONABLE_PENDING, (run.run_id,)
            ).fetchone() is not None:
                raise StaleRevisionError("search:unfinished_entries")
            con.execute(
                "UPDATE job_search_runs SET phase = ?, updated_at = ? WHERE run_id = ?", (phase, _now(), run.run_id)
            )

    def resume_run(
        self, preferences_id: str, expected_revision: int, run_id: str, preparation_contract: str
    ) -> JobSearchRun:
        with self.database.transaction() as con:
            row = con.execute(
                "SELECT r.* FROM job_search_runs r JOIN job_preferences p ON p.preferences_id = r.preferences_id "
                "WHERE r.run_id = ? AND r.preferences_id = ? AND r.preferences_revision = ? "
                "AND p.revision = ? AND r.is_current = 1",
                (run_id, preferences_id, expected_revision, expected_revision),
            ).fetchone()
            if (
                row is None
                or row["phase"]
                not in {"queueing", "preparing", "interrupted_queueing", "interrupted_preparing"}
                or row["preparation_contract"] != preparation_contract
            ):
                raise SearchResumeUnavailable("search:resume_unavailable")
            count, minimum, maximum = con.execute(
                "SELECT count(*), min(queue_position), max(queue_position) FROM job_search_results WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            # A fully committed queue is resumable even when every entry has
            # already settled, so a crash after the last commit can finalize.
            if count != row["expected_queue_count"] or (count and (minimum != 1 or maximum != count)):
                raise SearchResumeUnavailable("search:resume_unavailable")
            if row["phase"] != "preparing":
                con.execute(
                    "UPDATE job_search_runs SET phase = 'preparing', updated_at = ? WHERE run_id = ?", (_now(), run_id)
                )
                row = con.execute("SELECT * FROM job_search_runs WHERE run_id = ?", (run_id,)).fetchone()
            assert row is not None
            return _run(row)

    def save_outcome(self, run: JobSearchRun, job: Job, entry: JobSearchResultEntry) -> None:
        with self.database.transaction() as con:
            current = self._current(con, run.run_id, run.preferences_id, run.preferences_revision, run.revision)
            if current["phase"] != "preparing":
                raise StaleRevisionError("search:not_preparing")
            row = con.execute(
                "SELECT * FROM job_search_results WHERE run_id = ? AND job_id = ?", (run.run_id, job.job_id)
            ).fetchone()
            if (
                row is None
                or row["job_revision"] != job.revision
                or row["extraction_status"] != "pending"
                or entry.run_id != run.run_id
                or entry.preferences_id != run.preferences_id
                or entry.preferences_revision != run.preferences_revision
                or entry.job_id != job.job_id
                or entry.job_revision != job.revision
                or entry.queue_position != row["queue_position"]
                or entry.extraction_status == "pending"
            ):
                raise StaleRevisionError("search:stale_entry")
            if entry.extraction_status == "ready" and (job.requirements is None or job.description is None):
                raise ValueError("search:missing_requirements")
            self._upsert_job(con, job)
            stored_revision = con.execute("SELECT revision FROM jobs WHERE job_id = ?", (job.job_id,)).fetchone()[0]
            con.execute(
                "UPDATE job_search_results SET extraction_status = ?, reason = ?, job_revision = ? "
                "WHERE run_id = ? AND job_id = ?",
                (entry.extraction_status, entry.reason, stored_revision, run.run_id, job.job_id),
            )

    @staticmethod
    def _decode_job(con: sqlite3.Connection, row: sqlite3.Row) -> Job:
        job_id = row["job_id"]
        aliases = tuple(
            JobAlias(
                source=JobSourceKey(provider=alias["provider"], provider_job_id=alias["provider_job_id"]),
                url=alias["url"],
            )
            for alias in con.execute(
                "SELECT * FROM job_aliases WHERE job_id = ? ORDER BY provider, provider_job_id", (job_id,)
            )
        )
        data = {
            "schema_version": 1,
            "job_id": job_id,
            "revision": row["revision"],
            "canonical_source": {
                "provider": row["canonical_provider"],
                "provider_job_id": row["canonical_provider_job_id"],
            },
            "aliases": [alias.model_dump(mode="json") for alias in aliases],
            "fingerprint": json.loads(row["fingerprint"]) if row["fingerprint"] else None,
            "posting": json.loads(row["posting_json"]),
            "description": json.loads(row["description_json"]) if row["description_json"] else None,
            "requirements": json.loads(row["requirements_json"]) if row["requirements_json"] else None,
            "terminal": json.loads(row["terminal_json"]) if row["terminal_json"] else None,
        }
        return Job.model_validate_json(json.dumps(data))

    def identity_candidates(
        self, sources: tuple[JobSourceKey, ...], fingerprints: tuple[JobFingerprint, ...]
    ) -> tuple[Job, ...]:
        """Read exact keys and fingerprint candidates in one short snapshot transaction."""
        with self.database.transaction(write=False) as con:
            ids: set[str] = set()
            for source in sources:
                row = con.execute(
                    "SELECT job_id FROM job_aliases WHERE provider = ? AND provider_job_id = ?",
                    (source.provider, source.provider_job_id),
                ).fetchone()
                if row is not None:
                    ids.add(row["job_id"])
            for fingerprint in fingerprints:
                value = fingerprint.model_dump_json()
                ids.update(
                    row["job_id"]
                    for row in con.execute(
                        "SELECT job_id FROM jobs WHERE fingerprint = ? OR terminal_fingerprint = ?", (value, value)
                    )
                )
            jobs: list[Job] = []
            for job_id in sorted(ids):
                row = con.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
                if row is None:
                    raise PersistenceError("job:identity_changed")
                jobs.append(self._decode_job(con, row))
            return tuple(jobs)

    def current_run(self, preferences_id: str) -> JobSearchRun | None:
        with self.database.transaction(write=False) as con:
            row = con.execute(
                "SELECT r.* FROM job_search_runs r JOIN job_preferences p ON p.preferences_id = r.preferences_id "
                "WHERE r.preferences_id = ? AND r.is_current = 1 AND p.revision = r.preferences_revision",
                (preferences_id,),
            ).fetchone()
            return _run(row) if row is not None else None

    def list_entries(self, run: JobSearchRun) -> tuple[JobSearchResultEntry, ...]:
        """Return only the current run, with stale content exposed as unresolved."""
        with self.database.transaction(write=False) as con:
            self._current(con, run.run_id, run.preferences_id, run.preferences_revision, run.revision)
            rows = con.execute(
                "SELECT r.*, j.revision AS current_revision, j.terminal_json FROM job_search_results r "
                "JOIN jobs j ON j.job_id = r.job_id WHERE r.run_id = ? ORDER BY r.queue_position",
                (run.run_id,),
            )
            entries: list[JobSearchResultEntry] = []
            for row in rows:
                if row["terminal_json"] is not None:
                    continue
                stale = row["job_revision"] != row["current_revision"]
                entries.append(
                    JobSearchResultEntry(
                        run_id=run.run_id,
                        preferences_id=run.preferences_id,
                        preferences_revision=run.preferences_revision,
                        job_id=row["job_id"],
                        job_revision=row["job_revision"],
                        queue_position=row["queue_position"],
                        extraction_status="unresolved" if stale else row["extraction_status"],
                        reason="job_changed" if stale else row["reason"],
                    )
                )
            return tuple(entries)

    def read_pending(self, run: JobSearchRun, job_id: str) -> Job:
        """Read a pending nonterminal job under all current revision fences."""
        return self._read_job(run, job_id, "pending")

    def read_ready(self, run: JobSearchRun, job_id: str) -> Job:
        """Read a current prepared job with its sanitized description."""
        return self._read_job(run, job_id, "ready")

    def _read_job(self, run: JobSearchRun, job_id: str, status: str) -> Job:
        with self.database.transaction(write=False) as con:
            current = self._current(con, run.run_id, run.preferences_id, run.preferences_revision, run.revision)
            if status == "pending" and current["phase"] != "preparing":
                raise StaleRevisionError("search:not_preparing")
            row = con.execute(
                "SELECT j.*, r.job_revision AS observed_revision, r.extraction_status FROM jobs j "
                "JOIN job_search_results r ON r.job_id = j.job_id WHERE r.run_id = ? AND j.job_id = ?",
                (run.run_id, job_id),
            ).fetchone()
            if (
                row is None
                or row["revision"] != row["observed_revision"]
                or row["terminal_json"] is not None
                or row["extraction_status"] != status
            ):
                raise StaleRevisionError("search:stale_entry")
            job = self._decode_job(con, row)
            self._assert_nonterminal(con, job)
            if job.description is None or (status == "ready" and job.requirements is None):
                raise StaleRevisionError("search:missing_job_content")
            return job

    def cleanup_orphaned(self, limit: int = 32) -> int:
        if limit < 1 or limit > 32:
            raise ValueError("search:invalid_cleanup_limit")
        with self.database.transaction() as con:
            rows = con.execute(
                "SELECT j.job_id FROM jobs j WHERE (j.description_json IS NOT NULL OR j.requirements_json IS NOT NULL) "
                "AND NOT EXISTS (SELECT 1 FROM job_search_results x JOIN job_search_runs r ON r.run_id = x.run_id "
                "JOIN job_preferences p ON p.preferences_id = r.preferences_id "
                "WHERE x.job_id = j.job_id AND r.is_current = 1 AND p.revision = r.preferences_revision "
                "AND x.job_revision = j.revision AND j.terminal_json IS NULL) LIMIT ?",
                (limit,),
            ).fetchall()
            for row in rows:
                con.execute(
                    "UPDATE jobs SET description_json = NULL, requirements_json = NULL WHERE job_id = ?",
                    (row["job_id"],),
                )
            return len(rows)

    def cleanup_superseded(self, limit: int = 32) -> int:
        """Remove at most one batch of superseded membership rows and empty headers."""
        if limit < 1 or limit > 32:
            raise ValueError("search:invalid_cleanup_limit")
        with self.database.transaction() as con:
            rows = con.execute(
                "SELECT x.run_id, x.job_id FROM job_search_results x "
                "JOIN job_search_runs r ON r.run_id = x.run_id WHERE r.is_current = 0 LIMIT ?",
                (limit,),
            ).fetchall()
            for row in rows:
                con.execute(
                    "DELETE FROM job_search_results WHERE run_id = ? AND job_id = ?", (row["run_id"], row["job_id"])
                )
            con.execute(
                "DELETE FROM job_search_runs WHERE run_id IN (SELECT r.run_id FROM job_search_runs r "
                "WHERE r.is_current = 0 AND NOT EXISTS "
                "(SELECT 1 FROM job_search_results x WHERE x.run_id = r.run_id) LIMIT ?)",
                (limit,),
            )
            return len(rows)
