"""Data written by the released version (origin/main at 34f413f) still works after the upgrade (synthetic).

The fixtures in ``tests/fixtures/from_main`` were written by that code: an application database after loading a
résumé and recording three outcomes, and three runs paused at the document review, the final review and a CAPTCHA.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path

import pytest

from job_automation.entrypoints import _set_aside, app, bootstrap
from job_automation.entrypoints._run_driver import BrowserRunSession
from job_automation.entrypoints.config import AppSettings
from job_automation.forms.ports import PagePort
from job_automation.infrastructure.storage.outcome_repo import SQLiteOutcomeStore
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase, private_directory
from job_automation.jobs.application.pipeline import posting_key, resume_pipeline, run_pipeline
from job_automation.orchestration.run_graph import open_sqlite_checkpointer
from tests.support.forms_rig import _KNOWN, _form, _Rig
from tests.support.html_page import HtmlPage
from tests.support.pipeline_fakes import _Fakes, posting
from tests.support.sample_data import make_pair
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


@pytest.mark.parametrize("paused_at", ["doc_review", "final_review", "captcha"])
def test_a_run_paused_by_the_released_version_resumes(
    paused_at: str, database: SQLiteDatabase, tmp_path: Path
) -> None:
    _restore(f"checkpoint_{paused_at}.sql", tmp_path / "run-state.db")
    stored = {(k, n): v for k, n, v in json.loads((_FIXTURES / f"files_{paused_at}.json").read_text("utf-8"))}
    io, page = _Fakes([posting(paused_at)]), HtmlPage([_form(*_KNOWN, final=True)])
    store = SQLiteOutcomeStore(database, lambda _: False)
    handoffs: list[str] = []

    def read(key: str, name: str) -> bytes | None:
        value = stored.get((key, name))
        return None if value is None else (value if isinstance(value, str) else json.dumps(value)).encode()

    @asynccontextmanager
    async def launch(key: str, url: str) -> AsyncIterator[PagePort]:
        yield page

    def handoff() -> str:
        handoffs.append(paused_at)
        return "submitted"

    async def resume() -> None:
        saver = open_sqlite_checkpointer(tmp_path / "run-state.db")
        session = BrowserRunSession(launch, asyncio.get_running_loop())
        ports = replace(
            io.ports(), run_id=f"old-{paused_at}", read=read, stored_pair=make_pair, form_steps=_Rig(tmp_path).service,
            session=session, checkpointer=saver, outcomes=store, no_submit=True, owner_submits=True,
            on_form_ready=handoff, interrupts=lambda p: "approve" if p["kind"] == "doc_review" else "done",
        )  # fmt: skip
        try:
            report = await resume_pipeline(ports, run_id=ports.run_id, max_requests=1)
            assert (report.error, report.stopped) == ("", "after_form")
        finally:
            await session.aclose()
            saver.conn.close()

    asyncio.run(resume())

    assert handoffs == [paused_at] and page.clicks == 0 and io.tailored == []  # nothing written twice
    latest = store.latest()
    assert latest[posting_key(posting(paused_at))].outcome == "applied"
    assert {name: latest[posting_key(posting(name))].outcome for name in _OLD} == _OLD


def test_the_released_database_loads_searches_and_keeps_its_history(
    database: SQLiteDatabase, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = SQLiteOutcomeStore(database, lambda _: False)
    assert app.main(["status"]) == 0 and capsys.readouterr().err == ""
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
