"""Data written by the released version (origin/main at 34f413f) still works after the upgrade (synthetic).

The fixtures in ``tests/fixtures/from_main`` were written by that code: an application database after loading a
résumé and recording three outcomes.
"""

from __future__ import annotations

import asyncio
import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest

from job_automation.entrypoints import _set_aside, app, bootstrap
from job_automation.entrypoints.config import AppSettings
from job_automation.infrastructure.storage.outcome_repo import SQLiteOutcomeStore
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase, private_directory
from job_automation.jobs.application.pipeline import posting_key, run_pipeline
from tests.support.pipeline_fakes import _Fakes, posting
from tests.support.web_rig import SyntheticExtract, resume_pdf

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "from_main"
_OLD = {"done": "applied", "waiting": "parked", "no": "skipped"}


def _restore(name: str, target: Path) -> None:
    with sqlite3.connect(target) as connection:
        connection.executescript((_FIXTURES / name).read_text(encoding="utf-8"))
    target.chmod(0o600)


@pytest.fixture
def database(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SQLiteDatabase:
    root = tmp_path / "data"
    private_directory(root)
    _restore("application.sql", root / "application.db")
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(root))
    monkeypatch.setenv("JOB_AGENT_RUN_DIARY_DIR", str(tmp_path / "diary"))
    monkeypatch.setenv("NVIDIA_API_KEY", "synthetic")
    monkeypatch.setattr(bootstrap, "_llm_adapter", lambda *_: SyntheticExtract())
    upgraded = SQLiteDatabase(root / "application.db")
    assert upgraded.apply_migrations() == (8,)
    return upgraded


def test_the_released_database_loads_searches_and_keeps_its_history(
    database: SQLiteDatabase, tmp_path: Path
) -> None:
    store = SQLiteOutcomeStore(database, lambda _: False)
    found = bootstrap.build_intake_container(AppSettings()).service.get_active_state()
    assert found is not None and "alex@example.test" in found[0].model_dump_json()

    fakes = _Fakes([posting(name) for name in (*_OLD, "new")])
    ports = replace(fakes.ports(), outcomes=store, run_max_postings=4)
    report = asyncio.run(run_pipeline(ports, max_requests=2, backoff=0))

    assert report.error == "" and [job.posting.company for job in fakes.tailored] == ["Example new"]
    assert {r.job_key for r in store.parked()} >= {posting_key(posting("waiting"))}
    assert [e.why for e in _set_aside.set_aside(AppSettings())]

    resume = tmp_path / "resume.pdf"
    resume.write_bytes(resume_pdf())
    assert app.load_resume(AppSettings(), resume, private_lines=()).revision > found[0].revision
