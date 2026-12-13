"""JD-hash cache of validated job models (JE-04)."""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import replace
from pathlib import Path

import pytest

from job_automation.infrastructure.llm.job_inference import chunk_jd
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase, SQLiteJobModelCache
from job_automation.jobs.application.pipeline import PrescreenProfile, RunReport, run_pipeline
from job_automation.jobs.domain.models import JobModel, SkillReq
from tests.support.pipeline_fakes import FULL, _Fakes, posting

SKILLS = ("Python", "Go", "Rust", "Kafka", "Docker", "Java")


def _cache(tmp_path: Path) -> tuple[SQLiteDatabase, SQLiteJobModelCache]:
    database = SQLiteDatabase(tmp_path / "app.db")
    database.apply_migrations()
    return database, SQLiteJobModelCache(database)


def _run(fakes: _Fakes, cache: SQLiteJobModelCache, version: str = "v6", **extra: object) -> RunReport:
    ports = replace(fakes.ports(), cache=cache, prompt_version=version, **extra)  # type: ignore[arg-type]
    return asyncio.run(run_pipeline(ports, max_requests=3, backoff=0.0))


def test_cache_hit(tmp_path: Path) -> None:
    _, cache = _cache(tmp_path)
    assert _run(_Fakes([posting("a")]), cache).model_calls == 2  # extract + tailor
    second = _Fakes([posting("a")])
    assert _run(second, cache).model_calls == 1  # tailor only
    assert second.extracted == []


def test_cache_invalidation(tmp_path: Path) -> None:
    _, cache = _cache(tmp_path)
    _run(_Fakes([posting("a")]), cache)
    other = _Fakes([posting("a")])
    _run(other, cache, "v7")
    assert len(other.extracted) == 1
    edited = _Fakes([posting("a", FULL + "!")])  # one extra character changes the JD hash
    _run(edited, cache)
    assert len(edited.extracted) == 1


def test_cache_requires_prompt_version(tmp_path: Path) -> None:
    _, cache = _cache(tmp_path)
    with pytest.raises(ValueError):
        _run(_Fakes([posting("a")]), cache, "")


def test_cache_facts(tmp_path: Path) -> None:
    _, cache = _cache(tmp_path)
    fakes = _Fakes([posting("a")])
    report = _run(fakes, cache)
    assert fakes.files[(report.postings[0].key, "job.json")]["company"] == "Example a"
    stored = cache.get(hashlib.sha256(FULL.encode()).hexdigest(), "v6")
    assert stored is not None and stored.company == ""  # facts are injected after the cache
    skipped = _Fakes([posting("b")])
    blocked = PrescreenProfile(frozenset(), False, False)
    cleared = _run(skipped, cache, profile=lambda: blocked)  # prescreen passes (no skills named), then the cache hits
    assert cleared.postings[0].reason is None and skipped.extracted == []


def test_cache_corrupt(tmp_path: Path) -> None:
    database, cache = _cache(tmp_path)
    cache.put("h", "v6", JobModel(required_skills=(SkillReq(name="Python"),)))
    with database.transaction() as connection:
        connection.execute("UPDATE job_model_cache SET model_json = '{bad'")
    assert cache.get("h", "v6") is None
    cache.put("h", "v6", JobModel())
    assert cache.get("h", "v6") == JobModel()


def _real_chunks(text: str) -> list[str]:
    fakes = _Fakes([posting("a", text)])
    ports = replace(
        fakes.ports(),
        chunk=lambda jd: chunk_jd(jd, SKILLS),
        profile=lambda: PrescreenProfile(frozenset({"python"}), False, False),
    )
    asyncio.run(run_pipeline(ports, max_requests=3, backoff=0.0))
    return fakes.extracted


def test_prescreen_with_real_chunks() -> None:
    pad = "Synthetic platform work for example customers. " * 15
    headed = "Requirements\n- Go\n- Rust\n- Kafka\n- Docker\n- Java\n" + pad
    assert _real_chunks(headed) == []  # headed requirements below 60% owned: skipped, 0 calls
    headless = "Go, Rust, Kafka, Docker and Java.\n3+ years of Go\n" + pad
    assert len(_real_chunks(headless)) == 1  # no real heading: fail open, 1 call
