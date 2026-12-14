"""Job model prompt v7 cache invalidation (S27-01)."""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import replace
from pathlib import Path

from job_automation.infrastructure.llm.job_inference import JOB_MODEL_VERSION
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase, SQLiteJobModelCache
from job_automation.jobs.application.pipeline import run_pipeline
from job_automation.jobs.domain.models import JobModel
from tests.support.pipeline_fakes import FULL, _Fakes, posting


def test_v6_cache_row_not_returned(tmp_path: Path) -> None:  # S27-01
    database = SQLiteDatabase(tmp_path / "app.db")
    database.apply_migrations()
    cache = SQLiteJobModelCache(database)
    digest = hashlib.sha256(FULL.encode()).hexdigest()
    cache.put(digest, "job-model-extract-v6", JobModel(countries=("ZZ",)))
    fakes = _Fakes([posting("a")])
    ports = replace(fakes.ports(), cache=cache, prompt_version=JOB_MODEL_VERSION)
    asyncio.run(run_pipeline(ports, max_requests=3, backoff=0.0))
    assert len(fakes.extracted) == 1
    stored = cache.get(digest, JOB_MODEL_VERSION)
    assert stored is not None and stored.countries == ("CA",)

