"""Read stored jobs, to recognise a posting that was already applied to."""

from __future__ import annotations

import json
import sqlite3

from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.jobs.domain.models import Job, JobAlias, JobFingerprint, JobSourceKey
from job_automation.shared.errors import PersistenceError


def _decode_job(con: sqlite3.Connection, row: sqlite3.Row) -> Job:
    job_id = row["job_id"]
    aliases = [
        JobAlias(
            source=JobSourceKey(provider=alias["provider"], provider_job_id=alias["provider_job_id"]),
            url=alias["url"],
        ).model_dump(mode="json")
        for alias in con.execute(
            "SELECT * FROM job_aliases WHERE job_id = ? ORDER BY provider, provider_job_id", (job_id,)
        )
    ]
    data = {
        "schema_version": 1,
        "job_id": job_id,
        "revision": row["revision"],
        "canonical_source": {
            "provider": row["canonical_provider"],
            "provider_job_id": row["canonical_provider_job_id"],
        },
        "aliases": aliases,
        **{
            field: json.loads(row[column]) if row[column] else None
            for field, column in (
                ("fingerprint", "fingerprint"),
                ("description", "description_json"),
                ("requirements", "requirements_json"),
                ("terminal", "terminal_json"),
            )
        },
        "posting": json.loads(row["posting_json"]),
    }
    return Job.model_validate_json(json.dumps(data))


class SQLiteJobRepository:
    def __init__(self, database: SQLiteDatabase) -> None:
        self.database = database

    def identity_candidates(
        self, sources: tuple[JobSourceKey, ...], fingerprints: tuple[JobFingerprint, ...]
    ) -> tuple[Job, ...]:
        """Read exact keys and fingerprint candidates in one short snapshot transaction."""
        with self.database.transaction(write=False) as con:
            ids: set[str] = set()
            for source in sources:
                ids.update(
                    row["job_id"]
                    for row in con.execute(
                        "SELECT job_id FROM job_aliases WHERE provider = ? AND provider_job_id = ?",
                        (source.provider, source.provider_job_id),
                    )
                )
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
                jobs.append(_decode_job(con, row))
            return tuple(jobs)
