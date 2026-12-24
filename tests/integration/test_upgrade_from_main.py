"""Data written by the released version (origin/main at 34f413f) still works after the upgrade (synthetic).

The fixtures in ``tests/fixtures/from_main`` were written by that code: an application database after loading a
résumé and recording three outcomes.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from job_automation.entrypoints import bootstrap
from job_automation.entrypoints.config import AppSettings
from job_automation.infrastructure.storage.outcome_repo import SQLiteOutcomeStore
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase, private_directory
from job_automation.jobs.application.pipeline import unhandled
from job_automation.orchestration.run_edges import VersionStamp
from tests.support.pipeline_fakes import posting
from tests.support.web_rig import SyntheticExtract, read_resume, resume_pdf

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "from_main"
_OLD = {"done": 1, "waiting": 2, "no": 3}  # applied, parked, skipped
_VERSIONS = VersionStamp("e", "p")


def _restore(name: str, target: Path) -> None:
    with sqlite3.connect(target) as connection:
        script = (_FIXTURES / name).read_text(encoding="utf-8")
        for old, number in _OLD.items():
            script = script.replace(f"jobs.example.test/{old}?", f"job-boards.greenhouse.io/example/jobs/{number}?")
        connection.executescript(script)
    target.chmod(0o600)


@pytest.fixture
def database(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SQLiteDatabase:
    root = tmp_path / "data"
    private_directory(root)
    _restore("application.sql", root / "application.db")
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(root))
    monkeypatch.setenv("NVIDIA_API_KEY", "synthetic")
    monkeypatch.setattr(bootstrap, "NvidiaLLMAdapter", lambda *_: SyntheticExtract())
    upgraded = SQLiteDatabase(root / "application.db")
    assert upgraded.apply_migrations() == (8, 9)
    with upgraded.transaction(write=False) as rows:
        left = {row[0] for row in rows.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert left == {"schema_migrations", "candidates", "posting_outcomes", "posting_prints"}
    return upgraded


def test_the_released_database_loads_and_keeps_its_history(database: SQLiteDatabase) -> None:
    settings = AppSettings()
    found = bootstrap.build_intake_container(settings).service.active_candidate()
    assert found is not None and "alex@example.test" in found.model_dump_json()

    store = SQLiteOutcomeStore(database)
    offered = unhandled([posting(number) for number in range(1, 5)], store.latest(), _VERSIONS)
    assert {item.source_id for item in offered} == {"example:3", "example:4"}
    # sent or parked never comes back; a skip by older rules is judged again

    again = read_resume(settings, resume_pdf(), name="Alex Example", private=[])
    assert again.revision > found.revision and again.candidate_id == found.candidate_id
