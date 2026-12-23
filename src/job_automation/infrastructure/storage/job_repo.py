"""The job table of an older version, read to recognise a posting that was already applied to."""

from __future__ import annotations

import json

from job_automation.infrastructure.storage.sqlite import SQLiteDatabase


def applied_before(database: SQLiteDatabase, *keys: str) -> bool:
    """Whether a job stored under one of these keys (``provider:id`` or a fingerprint) was recorded as sent."""
    with database.transaction(write=False) as con:
        return con.execute(
            "WITH wanted AS (SELECT value FROM json_each(?)) "
            "SELECT 1 FROM jobs WHERE json_extract(terminal_json, '$.status') = 'APPLIED' AND ("
            "fingerprint IN wanted OR terminal_fingerprint IN wanted OR job_id IN "
            "(SELECT job_id FROM job_aliases WHERE provider || ':' || provider_job_id IN wanted)) LIMIT 1",
            (json.dumps(keys),),
        ).fetchone() is not None
