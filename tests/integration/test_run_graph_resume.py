"""S31-04 (S17): durable resume on a SqliteSaver under a tmp app-data root, the run lock, bootstrap composition."""

from __future__ import annotations

import asyncio
import os
import stat
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from job_automation.entrypoints import bootstrap
from job_automation.entrypoints.config import AppSettings
from job_automation.infrastructure.locking.local_lock import AdvisoryLock
from job_automation.infrastructure.storage.outcome_repo import SQLiteOutcomeStore, SQLiteSubmitLedger
from job_automation.jobs.application.pipeline import (
    PipelinePorts,
    RunReport,
    posting_key,
    resume_pipeline,
    run_pipeline,
)
from job_automation.orchestration import run_graph
from job_automation.orchestration.run_edges import GRAPH_VERSION, DocRef, OutcomeRecord
from job_automation.resolve.application.service import ResolveService
from tests.support.pipeline_fakes import _Fakes, posting
from tests.support.run_graph_fakes import (
    VERSIONS,
    FakeOutcomes,
    FakeSession,
    FakeSubmitLedger,
    ScriptedHandler,
    ScriptedSteps,
    interactive_ports,
    stored_reader,
    synthetic_pair,
)


class _Pause:
    """An InterruptHandler that stops the run (Ctrl-C) at the first payload of the given kind."""

    def __init__(self, stop_at: str, **answers: list[Any]) -> None:
        self.stop_at, self.scripted = stop_at, ScriptedHandler(**answers)

    def __call__(self, payload: Any) -> Any:
        if payload["kind"] == self.stop_at:
            raise KeyboardInterrupt
        return self.scripted(payload)


def _ports(
    fakes: _Fakes,
    handler: Any,
    steps: ScriptedSteps,
    session: FakeSession,
    store: FakeOutcomes,
    saver: Any,
    **more: Any,
) -> PipelinePorts:
    return interactive_ports(
        fakes,
        handler,
        steps,
        session,
        outcomes=store,
        versions=lambda: VERSIONS,
        checkpointer=saver,
        read=stored_reader(fakes.files),
        stored_pair=synthetic_pair,
        **more,
    )


def _run(ports: PipelinePorts) -> RunReport:
    return asyncio.run(run_pipeline(ports, max_requests=3, backoff=0.0))


def _resume(ports: PipelinePorts, run_id: str | None = None) -> RunReport:
    return asyncio.run(resume_pipeline(ports, run_id=run_id))


def _paused_run(root: Path, stop_at: str, script: list[str], **answers: list[Any]) -> tuple[_Fakes, FakeOutcomes]:
    fakes, store = _Fakes([posting("good")]), FakeOutcomes()
    saver = bootstrap.open_run_state(root)
    try:
        ports = _ports(fakes, _Pause(stop_at, **answers), ScriptedSteps(script), FakeSession(), store, saver)
        assert _run(ports).stopped == "paused"
    finally:
        saver.conn.close()
    return fakes, store


def test_resume_fresh_graph_after_tailor(tmp_path: Path) -> None:
    """S31-04: stop at the document review, restart with new objects: no search, no extraction, no writer call."""
    root = tmp_path / "app"
    fakes1, store = _paused_run(root, "doc_review", ["auto_submit"])
    assert (len(fakes1.extracted), len(fakes1.tailored)) == (1, 1)
    state_file = root / "run-state.db"
    assert stat.S_IMODE(state_file.stat().st_mode) == 0o600 and stat.S_IMODE(root.stat().st_mode) == 0o700

    fakes2, steps2, session2 = _Fakes([posting("good")]), ScriptedSteps(["auto_submit"]), FakeSession()
    fakes2.files.update(fakes1.files)
    saver = bootstrap.open_run_state(root)
    try:
        assert run_graph.latest_unfinished(saver) == "run-1"
        handler = ScriptedHandler(doc_review=["approve"])
        report = _resume(_ports(fakes2, handler, steps2, session2, store, saver))
        assert run_graph.latest_unfinished(saver) is None  # a clean finish deletes the thread
    finally:
        saver.conn.close()
    assert (fakes2.queries, fakes2.extracted, fakes2.tailored) == ([], [], [])
    assert (report.stopped, report.form_status, steps2.clicks) == ("after_form", "applied", 1)
    assert store.seen[posting_key(posting("good"))].outcome == "applied"

    baseline_fakes, baseline_store = _Fakes([posting("good")]), FakeOutcomes()
    handler_b = ScriptedHandler(doc_review=["approve"])
    baseline = _run(
        interactive_ports(
            baseline_fakes, handler_b, ScriptedSteps(["auto_submit"]), FakeSession(),
            outcomes=baseline_store, versions=lambda: VERSIONS,
        )
    )  # fmt: skip
    assert [(p.key, p.status) for p in report.postings] == [(p.key, p.status) for p in baseline.postings]
    assert store.seen[posting_key(posting("good"))].outcome == baseline_store.seen[posting_key(posting("good"))].outcome


def test_resume_after_restart_reopens_page(tmp_path: Path) -> None:
    """S31-04: stop at the final review; after a restart the form reopens and refills, then the review shows again."""
    root = tmp_path / "app"
    fakes1, store = _paused_run(root, "final_review", ["review"], doc_review=["approve"])
    fakes2, steps2, session2 = _Fakes([posting("good")]), ScriptedSteps(["review"]), FakeSession()
    fakes2.files.update(fakes1.files)
    saver = bootstrap.open_run_state(root)
    try:
        handler = ScriptedHandler(final_review=["submit"])
        report = _resume(_ports(fakes2, handler, steps2, session2, store, saver), run_id="run-1")
    finally:
        saver.conn.close()
    assert handler.kinds() == ["final_review"]
    assert len(session2.opened) == 1 and len(steps2.fills) == 1 and steps2.fills[0][1] is None  # reset cursor, refilled
    assert fakes2.tailored == [] and (report.form_status, steps2.clicks) == ("applied", 1)


def test_resume_without_handler_keeps_the_thread(tmp_path: Path) -> None:
    """FR-F2: a resume with no interrupt handler reports paused and keeps the checkpoint thread."""
    root = tmp_path / "app"
    fakes1, store = _paused_run(root, "doc_review", ["auto_submit"])
    fakes2, session2 = _Fakes([posting("good")]), FakeSession()
    fakes2.files.update(fakes1.files)
    saver = bootstrap.open_run_state(root)
    try:
        ports = _ports(fakes2, ScriptedHandler(), ScriptedSteps(["auto_submit"]), session2, store, saver)
        report = _resume(replace(ports, interrupts=None))
        assert run_graph.latest_unfinished(saver) == "run-1"
        assert report.stopped == "paused" and "run --resume run-1" in report.next_step
        handler = ScriptedHandler(doc_review=["approve"])
        done = _resume(_ports(fakes2, handler, ScriptedSteps(["auto_submit"]), FakeSession(), store, saver))
        assert done.form_status == "applied" and run_graph.latest_unfinished(saver) is None
    finally:
        saver.conn.close()


def test_resume_refuses_other_graph_version(tmp_path: Path) -> None:
    """S31-04: a checkpoint of another graph version is refused, nothing runs, the exit is not an error."""
    root = tmp_path / "app"
    fakes1, store = _paused_run(root, "doc_review", ["auto_submit"])
    fakes2 = _Fakes([posting("good")])
    fakes2.files.update(fakes1.files)
    saver = bootstrap.open_run_state(root)
    try:
        ports = _ports(fakes2, ScriptedHandler(), ScriptedSteps([]), FakeSession(), store, saver)
        graph = run_graph.build_run_graph(ports, max_requests=3, backoff=0.0, checkpointer=saver)
        graph.update_state({"configurable": {"thread_id": "run-1"}}, {"graph_version": GRAPH_VERSION - 1})
        report = _resume(ports, run_id="run-1")
        assert run_graph.latest_unfinished(saver) == "run-1"  # the checkpoint is kept
    finally:
        saver.conn.close()
    assert (report.error, report.stopped) == ("run:resume_incompatible", "no_postings")
    assert (fakes2.queries, fakes2.extracted, fakes2.tailored) == ([], [], [])


def test_resume_none_unfinished(tmp_path: Path) -> None:
    """S31-04: an empty run-state database has nothing to resume."""
    fakes, store = _Fakes([posting("good")]), FakeOutcomes()
    saver = bootstrap.open_run_state(tmp_path / "app")
    try:
        ports = _ports(fakes, ScriptedHandler(), ScriptedSteps([]), FakeSession(), store, saver)
        by_default, by_id = _resume(ports), _resume(ports, run_id="run-404")
    finally:
        saver.conn.close()
    for report in (by_default, by_id):
        assert (report.error, report.stopped) == ("run:no_unfinished", "no_postings")
    assert fakes.queries == []


def test_run_locked(tmp_path: Path) -> None:
    """S31-04 (A11): a second run or resume while the lock is held stops with `run:locked`, before any search."""
    lock = AdvisoryLock(tmp_path / "run.lock")
    held = lock.try_acquire()
    assert held is not None
    fakes, store = _Fakes([posting("good")]), FakeOutcomes()
    saver = bootstrap.open_run_state(tmp_path / "app")
    try:
        ports = _ports(fakes, ScriptedHandler(), ScriptedSteps([]), FakeSession(), store, saver, run_lock=lock)
        reports = (_run(ports), _resume(ports))
    finally:
        saver.conn.close()
        held.release()
    for report in reports:
        assert (report.stopped, report.error) == ("error", "run:locked")
    assert fakes.queries == []
    free = lock.try_acquire()  # the lock is not leaked by the refused runs
    assert free is not None
    free.release()


def test_run_state_fails_closed_when_unavailable(tmp_path: Path) -> None:
    """S31-04: `run_state:unavailable` before any search when the state directory cannot be used."""
    blocker = tmp_path / "app"
    blocker.write_text("not a directory")
    with pytest.raises(Exception, match="run_state:unavailable"):
        bootstrap.open_run_state(blocker)


def test_fake_ledger_refuses_second_attempt_per_posting() -> None:
    """A20: the in-memory ledger of the fakes and the graph fallback match production: one attempt per posting."""
    for ledger in (FakeSubmitLedger(), run_graph._MemoryLedger()):
        assert ledger.reserve("idem-a", "run-1", "posting") is True
        assert ledger.reserve("idem-b", "run-2", "posting") is False
        assert ledger.reserve("idem-c", "run-2", "other") is True


def test_bootstrap_builds_real_outcomes_ledger_and_resolver(tmp_path: Path) -> None:
    """P3-F3/F6: services as bootstrap builds them: the real stores, the stored employer, a closed posting leaves."""
    settings = AppSettings(app_data_root=tmp_path / "app")
    ports = bootstrap.build_pipeline_ports(settings, title="Python Developer", location="CA")
    assert isinstance(ports.outcomes, SQLiteOutcomeStore)
    assert isinstance(ports.submit_ledger, SQLiteSubmitLedger)
    assert isinstance(ports.resolver, ResolveService)
    assert ports.run_lock is not None and ports.checkpointer is not None and ports.versions is not None
    assert ports.run_max_postings == 3
    stamp = ports.versions()
    assert stamp.extractor and stamp.matcher and stamp.catalog_rev
    key, identity = "abc123def456", posting_key(posting("good"))
    ports.write(key, "jd.json", {"title": "Python Developer", "company": "Acme Corp", "text": "x"})
    doc = DocRef(job_key=key, kind="resume", revision=1, sha256="a" * 64, relpath=f"{key}/resume.txt")
    ports.outcomes.record(ports.run_id, identity, OutcomeRecord("parked", "DOCS:flag", None, stamp, (doc,), key))
    assert ports.resolver is not None
    shown = ports.resolver.pending(ports.outcomes.parked())
    assert [(item["job_key"], item["employer"], item["resumable"]) for item in shown] == [(identity, "Acme Corp", True)]
    ports.resolver.close(identity)
    assert ports.outcomes.parked() == []
    assert ports.resolver.pending(ports.outcomes.parked()) == []
    assert ports.submit_ledger.reserve("i1", ports.run_id, identity) is True
    assert ports.submit_ledger.reserve("i2", "run-later", identity) is False
    assert os.stat(settings.app_data_root / "run-state.db").st_mode & 0o077 == 0


def test_resolve_service_requires_an_outcome_store() -> None:
    """The ResolveService outcome store is a required dependency: no silent no-op close."""
    with pytest.raises(TypeError, match="outcomes"):
        ResolveService(forms=None, repository=None, candidate=lambda: None, save_profile=lambda p: None, port=None)  # type: ignore[call-arg, arg-type]
