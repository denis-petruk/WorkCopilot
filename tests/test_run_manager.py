"""Phase 19-20: single-run lifecycle, tokens, replay, artifacts, usage, redaction."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from support.quality_fixtures import golden_report

from application.ports import UsageSnapshot
from domain.tailoring import ApplicationPackage, TailoringAuditReport
from presentation.run_manager import RunConflict, RunManager, StaleInterrupt
from presentation.web_contracts import RunRequest


class _Interrupt:
    def __init__(self, value: dict[str, Any]) -> None:
        self.value = value


class _Graph:
    def __init__(self, first: dict[str, Any], second: dict[str, Any]) -> None:
        self.first = first
        self.second = second
        self.calls: list[Any] = []
        self.browser = _Browser()

    async def ainvoke(self, payload: Any, config: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(payload)
        return self.first if len(self.calls) == 1 else self.second


class _Browser:
    def __init__(self) -> None:
        self.closed = False

    async def close(self) -> None:
        self.closed = True


class _Library:
    def __init__(self, path: Path) -> None:
        self.path = path

    def list_available(self) -> tuple[()]:
        return ()

    def resolve(self, resume_id: str) -> Path | None:
        return self.path


class _LLM:
    def __init__(self) -> None:
        self.reset_calls = 0
        self.usage = UsageSnapshot(calls=2, prompt_tokens=30, completion_tokens=10)

    def reset_usage(self) -> None:
        self.reset_calls += 1

    def usage_snapshot(self) -> UsageSnapshot:
        return self.usage


def _package(tmp_path: Path) -> ApplicationPackage:
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4")
    cover = tmp_path / "cover_letter.pdf"
    cover.write_bytes(b"%PDF-1.4")
    return ApplicationPackage(
        resume_pdf=resume,
        cover_letter_pdf=cover,
        audit=TailoringAuditReport(rule_results={"one_page": True}, page_count=1, passed=True),
        quality=golden_report(),
    )


def _manager(tmp_path: Path, first: dict[str, Any], second: dict[str, Any]) -> tuple[RunManager, _Graph, _LLM]:
    graph = _Graph(first, second)
    llm = _LLM()
    manager = RunManager(
        graph_factory=lambda: graph,
        resume_library=_Library(tmp_path / "resume.pdf"),
        output_root=tmp_path,
        llm=llm,
    )
    return manager, graph, llm


def _first(tmp_path: Path, **overrides: Any) -> dict[str, Any]:
    payload = {
        "stage": "review_submission",
        "company": "Cedar Labs",
        "title": "Data Analyst",
        "job_url": "https://example.test/job",
        "unanswered_fields": [],
        "warnings": [],
        "blocked": False,
        "retry_exhausted": False,
        "audit": {"page_count": 1, "passed": True},
        "quality": golden_report().model_dump(mode="json"),
        "paths": {"resume_pdf": str(tmp_path / "resume.pdf")},
    }
    payload.update(overrides)
    return {
        "__interrupt__": [_Interrupt(payload)],
        "job_results": [1, 2],
        "processed_count": 0,
        "current_package": _package(tmp_path),
        "fill_attempt": 2,
        "retry_exhausted": False,
        "review_blocked": False,
    }


def test_start_snapshot_conflict_and_answer(tmp_path: Path) -> None:
    manager, graph, llm = _manager(tmp_path, _first(tmp_path), {"processed_count": 1, "job_results": []})

    async def scenario() -> None:
        snapshot = await manager.start(RunRequest(resume_id="0123456789abcdef"))
        assert llm.reset_calls == 1
        await manager.wait(snapshot.run_id)
        waiting = manager.snapshot(snapshot.run_id)
        assert waiting.status == "waiting"
        assert waiting.queue_total == 2
        assert waiting.retry_attempt == 2
        assert waiting.usage.calls == 2
        assert waiting.pending is not None and waiting.pending.stage == "review_submission"
        with pytest.raises(RunConflict):
            await manager.start(RunRequest(resume_id="0123456789abcdef"))
        pending = waiting.pending
        assert pending is not None
        await manager.answer(
            snapshot.run_id,
            pending.interrupt_id,
            "review_submission",
            {"outcome": "applied", "acknowledged_manual_submit": True},
        )
        await manager.wait(snapshot.run_id)
        assert manager.snapshot(snapshot.run_id).status == "done"
        assert graph.browser.closed is True

    asyncio.run(scenario())


def test_stale_replayed_and_mismatched_answers_are_rejected(tmp_path: Path) -> None:
    manager, _, _ = _manager(tmp_path, _first(tmp_path), {"processed_count": 1, "job_results": []})

    async def scenario() -> None:
        snapshot = await manager.start(RunRequest(resume_id="0123456789abcdef"))
        await manager.wait(snapshot.run_id)
        pending = manager.snapshot(snapshot.run_id).pending
        assert pending is not None
        with pytest.raises(StaleInterrupt):
            await manager.answer(snapshot.run_id, pending.interrupt_id, "approve_review_job", {"approved": True})
        await manager.answer(snapshot.run_id, pending.interrupt_id, "review_submission", "retry")
        await manager.wait(snapshot.run_id)
        with pytest.raises(StaleInterrupt):
            await manager.answer(snapshot.run_id, pending.interrupt_id, "review_submission", "retry")

    asyncio.run(scenario())


def test_cancel_closes_and_blocks_answers(tmp_path: Path) -> None:
    async def hang(payload: Any, config: dict[str, Any]) -> dict[str, Any]:
        await asyncio.sleep(3600)
        return {}

    graph = _Graph({}, {})
    graph.ainvoke = hang  # type: ignore[method-assign]
    manager = RunManager(
        graph_factory=lambda: graph,
        resume_library=_Library(tmp_path / "resume.pdf"),
        output_root=tmp_path,
        llm=_LLM(),
    )

    async def scenario() -> None:
        snapshot = await manager.start(RunRequest(resume_id="0123456789abcdef"))
        await manager.cancel(snapshot.run_id)
        assert manager.snapshot(snapshot.run_id).status == "cancelled"
        assert graph.browser.closed is True
        with pytest.raises(StaleInterrupt):
            await manager.answer(snapshot.run_id, "x", "review_submission", "retry")

    asyncio.run(scenario())


def test_unknown_and_lost_runs(tmp_path: Path) -> None:
    manager, _, _ = _manager(tmp_path, _first(tmp_path), {})
    with pytest.raises(KeyError):
        manager.snapshot("missing")
    manager.mark_lost("l" * 22)
    assert manager.snapshot("l" * 22).status == "lost"


def test_events_replay_and_gap(tmp_path: Path) -> None:
    manager, _, _ = _manager(tmp_path, _first(tmp_path), {"processed_count": 1, "job_results": []})

    async def scenario() -> None:
        snapshot = await manager.start(RunRequest(resume_id="0123456789abcdef"))
        await manager.wait(snapshot.run_id)
        frames = list(manager.events(snapshot.run_id))
        kinds = [frame["kind"] for _, frame in frames]
        assert "started" in kinds and "interrupt" in kinds and "quality" in kinds
        last = frames[-1][0]
        assert list(manager.events(snapshot.run_id, last)) == []
        gap = list(manager.events(snapshot.run_id, 999))
        assert gap and gap[0][1]["kind"] == "snapshot"

    asyncio.run(scenario())


def test_artifacts_are_registered_and_contained(tmp_path: Path) -> None:
    manager, _, _ = _manager(
        tmp_path,
        _first(tmp_path),
        {"processed_count": 1, "job_results": []},
    )

    async def scenario() -> None:
        snapshot = await manager.start(RunRequest(resume_id="0123456789abcdef"))
        await manager.wait(snapshot.run_id)
        pending = manager.snapshot(snapshot.run_id).pending
        assert pending is not None and pending.review_submission is not None
        bundle = pending.review_submission.artifacts
        assert bundle is not None and bundle.cover_letter is not None
        path, filename = manager.artifact(bundle.resume.artifact_id)
        assert path.is_file() and filename == "resume.pdf"
        with pytest.raises(KeyError):
            manager.artifact("not-registered")
        with pytest.raises(KeyError):
            manager.artifact("../escape")

    asyncio.run(scenario())


def test_secret_lines_are_redacted_before_enqueue(tmp_path: Path) -> None:
    async def boom(payload: Any, config: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("password: hunter2-super-secret")

    graph = _Graph({}, {})
    graph.ainvoke = boom  # type: ignore[method-assign]
    manager = RunManager(
        graph_factory=lambda: graph,
        resume_library=_Library(tmp_path / "resume.pdf"),
        output_root=tmp_path,
        llm=_LLM(),
    )

    async def scenario() -> None:
        snapshot = await manager.start(RunRequest(resume_id="0123456789abcdef"))
        await manager.wait(snapshot.run_id)
        assert manager.snapshot(snapshot.run_id).status == "failed"
        frames = [frame for _, frame in manager.events(snapshot.run_id) if frame["kind"] == "error"]
        assert frames and "hunter2" not in str(frames[0])

    asyncio.run(scenario())


def test_streamed_progress_and_actual_outcomes(tmp_path: Path) -> None:
    from types import SimpleNamespace

    first = SimpleNamespace(
        job=SimpleNamespace(company="A", title="First", job_url="https://example.test/a"),
        fit_score=90,
        canonical_url="https://example.test/a",
    )
    second = SimpleNamespace(
        job=SimpleNamespace(company="B", title="Second", job_url="https://example.test/b"),
        fit_score=80,
        canonical_url="https://example.test/b",
    )
    reached = asyncio.Event()
    proceed = asyncio.Event()

    class StreamingGraph(_Graph):
        async def astream(self, payload: Any, config: dict[str, Any], *, stream_mode: str) -> Any:
            yield {"job_results": [first, second], "processed_count": 0}
            reached.set()
            await proceed.wait()
            yield {"job_results": [second], "processed_count": 0, "skipped_urls": [first.canonical_url]}
            yield {
                "job_results": [],
                "processed_count": 1,
                "skipped_urls": [first.canonical_url],
                "applied_urls": [second.canonical_url],
            }

    graph = StreamingGraph({}, {})
    manager = RunManager(
        graph_factory=lambda: graph, resume_library=_Library(tmp_path / "r.pdf"), output_root=tmp_path, llm=_LLM()
    )

    async def scenario() -> None:
        snapshot = await manager.start(RunRequest(resume_id="0123456789abcdef"))
        await asyncio.wait_for(reached.wait(), timeout=0.1)
        assert manager.snapshot(snapshot.run_id).queue_total == 2
        assert any(frame["kind"] == "progress" for _, frame in manager.events(snapshot.run_id))
        proceed.set()
        await manager.wait(snapshot.run_id)
        assert [row.decision for row in manager.snapshot(snapshot.run_id).queue] == ["skipped", "applied"]
        done = list(manager.events(snapshot.run_id))[-1][1]
        assert done["usage"]["calls"] == 2

    asyncio.run(scenario())


def test_previous_run_is_lost_after_manager_restart(tmp_path: Path) -> None:
    async def scenario() -> None:
        manager, _, _ = _manager(tmp_path, {}, {})
        snapshot = await manager.start(RunRequest(resume_id="0123456789abcdef"))
        await manager.wait(snapshot.run_id)
        restarted, _, _ = _manager(tmp_path, {}, {})
        assert restarted.snapshot(snapshot.run_id).status == "lost"
        with pytest.raises(KeyError):
            restarted.snapshot("unrecognized")

    asyncio.run(scenario())


def test_retry_progress_streams_before_form_node_finishes(tmp_path: Path) -> None:
    reached = asyncio.Event()
    proceed = asyncio.Event()

    class RetryGraph(_Graph):
        async def astream(self, payload: Any, config: dict[str, Any], *, stream_mode: Any) -> Any:
            yield ("values", {"job_results": [], "processed_count": 0})
            yield ("custom", {"retry_attempt": 2})
            reached.set()
            await proceed.wait()
            yield ("values", {"job_results": [], "processed_count": 0, "fill_attempt": 2})

    manager = RunManager(
        graph_factory=lambda: RetryGraph({}, {}),
        resume_library=_Library(tmp_path / "resume.pdf"),
        output_root=tmp_path,
        llm=_LLM(),
    )

    async def scenario() -> None:
        run = await manager.start(RunRequest(resume_id="0123456789abcdef"))
        await asyncio.wait_for(reached.wait(), timeout=0.5)
        assert manager.snapshot(run.run_id).retry_attempt == 2
        proceed.set()
        await manager.wait(run.run_id)

    asyncio.run(scenario())


def test_current_and_quality_clear_when_job_changes(tmp_path: Path) -> None:
    from types import SimpleNamespace

    manager, _, _ = _manager(tmp_path, {}, {})
    import presentation.run_manager as module

    run = module._Run(run_id="r", request=RunRequest(resume_id="0123456789abcdef"))
    job = SimpleNamespace(company="A", title="One", job_url="https://example.test/a")
    ranked = SimpleNamespace(job=job, canonical_url=job.job_url)
    asyncio.run(manager._sync(run, {"current_ranked": ranked, "current_package": _package(tmp_path)}))
    assert run.current is not None and run.quality is not None
    asyncio.run(manager._sync(run, {"current_ranked": None, "current_package": None}))
    assert run.current is None and run.quality is None and run.bundle is None


def test_live_logs_are_redacted(tmp_path: Path) -> None:
    import logging

    logged = asyncio.Event()
    proceed = asyncio.Event()

    class LogGraph(_Graph):
        async def astream(self, payload: Any, config: dict[str, Any], *, stream_mode: Any) -> Any:
            logging.getLogger("application.synthetic").warning("password: hunter2-super-secret")
            logged.set()
            await proceed.wait()
            yield ("values", {})

    manager = RunManager(
        graph_factory=lambda: LogGraph({}, {}),
        resume_library=_Library(tmp_path / "r.pdf"),
        output_root=tmp_path,
        llm=_LLM(),
    )

    async def scenario() -> None:
        run = await manager.start(RunRequest(resume_id="0123456789abcdef"))
        await asyncio.wait_for(logged.wait(), timeout=0.5)
        await asyncio.sleep(0)
        logs = [
            frame for _, frame in manager.events(run.run_id) if frame.get("message") and frame["kind"] == "progress"
        ]
        assert logs and "hunter2" not in str(logs)
        proceed.set()
        await manager.wait(run.run_id)

    asyncio.run(scenario())


def test_critical_backpressure_waits_for_ack_without_loss(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import presentation.run_manager as module

    monkeypatch.setattr(module, "MAX_EVENTS", 1)
    manager, _, _ = _manager(tmp_path, {}, {})
    run = module._Run(run_id="r", request=RunRequest(resume_id="0123456789abcdef"))
    manager._run = run

    async def scenario() -> None:
        await manager._emit_critical(run, "interrupt", {"number": 1})
        blocked = asyncio.create_task(manager._emit_critical(run, "done", {"number": 2}))
        await asyncio.sleep(0)
        assert not blocked.done()
        assert [frame[1]["number"] for frame in manager.events("r")] == [1]
        manager.acknowledge("r", 1)
        await asyncio.wait_for(blocked, 0.5)
        assert [frame[1]["number"] for frame in manager.events("r", 1)] == [2]

    asyncio.run(scenario())


def test_replay_gap_preserves_later_critical_events(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import presentation.run_manager as module

    monkeypatch.setattr(module, "MAX_EVENTS", 2)
    manager, _, _ = _manager(tmp_path, {}, {})
    run = module._Run(run_id="r", request=RunRequest(resume_id="0123456789abcdef"))
    manager._run = run
    manager._emit(run, "started", {})
    manager._emit(run, "log", {})
    asyncio.run(manager._emit_critical(run, "interrupt", {"number": 3}))
    frames = list(manager.events("r", 1))
    assert frames[0][1]["kind"] == "snapshot"
    assert frames[-1][1]["kind"] == "interrupt"


def test_oversized_critical_events_are_preserved_in_order_and_never_persisted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import presentation.run_manager as module

    monkeypatch.setattr(module, "MAX_EVENT_BYTES", 100)
    manager, _, _ = _manager(tmp_path, {}, {})
    run = module._Run(run_id="r", request=RunRequest(resume_id="0123456789abcdef"))
    manager._run = run

    async def scenario() -> None:
        await manager._emit_critical(run, "interrupt", {"number": 1})
        await manager._emit_critical(run, "quality", {"blob": "x" * 400})
        await manager._emit_critical(run, "done", {"blob": "y" * 400})
        assert run.seq == 3
        assert [event.seq for event in run.events] == [1, 2, 3]
        assert [len(str(event.payload)) > 100 for event in run.events] == [False, True, True]
        frames = list(manager.events("r"))
        assert [frame["kind"] for _, frame in frames] == ["interrupt", "quality", "done"]
        assert [seq for seq, _ in frames] == [1, 2, 3]
        assert frames[1][1]["blob"] == "x" * 400
        assert frames[2][1]["blob"] == "y" * 400
        # Disposable frames are still evicted; pinned critical frames never are.
        manager._emit(run, "log", {"message": "z" * 500})
        assert run.lost_events == 1
        assert [event.kind for event in run.events] == ["interrupt", "quality", "done"]
        assert list(tmp_path.iterdir()) == []

    asyncio.run(scenario())


def test_disconnected_client_pauses_delivery_without_losing_oversized_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import presentation.run_manager as module

    monkeypatch.setattr(module, "MAX_EVENTS", 1)
    monkeypatch.setattr(module, "MAX_EVENT_BYTES", 100)
    manager, _, _ = _manager(tmp_path, {}, {})
    run = module._Run(run_id="r", request=RunRequest(resume_id="0123456789abcdef"))
    manager._run = run

    async def scenario() -> None:
        await manager._emit_critical(run, "interrupt", {"blob": "i" * 200})
        paused = asyncio.create_task(manager._emit_critical(run, "done", {"blob": "d" * 200}))
        await asyncio.sleep(0)
        assert not paused.done()
        # Nothing was delivered to the absent client, and nothing oversized was dropped.
        assert [frame["kind"] for _, frame in manager.events("r")] == ["interrupt"]
        assert list(manager.events("r"))[0][1]["blob"] == "i" * 200
        manager.acknowledge("r", 1)
        await asyncio.wait_for(paused, 0.5)
        replay = list(manager.events("r", 1))
        assert replay[-1][1]["kind"] == "done"
        assert replay[-1][1]["blob"] == "d" * 200

    asyncio.run(scenario())


def test_oversized_event_beyond_pinned_budget_is_admitted_then_backpressured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import presentation.run_manager as module

    monkeypatch.setattr(module, "MAX_CRITICAL_BYTES", 64)
    manager, _, _ = _manager(tmp_path, {}, {})
    run = module._Run(run_id="r", request=RunRequest(resume_id="0123456789abcdef"))
    manager._run = run

    async def scenario() -> None:
        await manager._emit_critical(run, "error", {"blob": "e" * 500})
        assert run.seq == 1 and run.events[0].payload["blob"] == "e" * 500
        paused = asyncio.create_task(manager._emit_critical(run, "done", {"number": 2}))
        await asyncio.sleep(0)
        assert not paused.done()
        manager.acknowledge("r", 1)
        await asyncio.wait_for(paused, 0.5)
        assert [frame["kind"] for _, frame in manager.events("r", 1)] == ["done"]

    asyncio.run(scenario())


def test_reconnect_replay_after_gap_keeps_critical_payloads_and_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import presentation.run_manager as module

    monkeypatch.setattr(module, "MAX_EVENTS", 3)
    manager, _, _ = _manager(tmp_path, {}, {})
    run = module._Run(run_id="r", request=RunRequest(resume_id="0123456789abcdef"))
    manager._run = run

    async def scenario() -> None:
        manager._emit(run, "started", {})
        manager._emit(run, "log", {"message": "first"})
        await manager._emit_critical(run, "interrupt", {"blob": "q" * 300})
        manager._emit(run, "log", {"message": "second"})
        assert run.lost_events == 1
        replayed = list(manager.events("r", 1))
        assert [seq for seq, _ in replayed] == [2, 3, 4]
        assert [frame["kind"] for _, frame in replayed] == ["snapshot", "interrupt", "progress"]
        assert replayed[0][1]["run"]["lost_events"] == 1
        assert replayed[1][1]["blob"] == "q" * 300
        # Acknowledging the interrupt drops only processed frames and keeps later ones.
        manager.acknowledge("r", 3)
        assert [event.seq for event in run.events] == [4]
        after_ack = list(manager.events("r", 1))
        assert [frame["kind"] for _, frame in after_ack] == ["snapshot", "progress"]
        manager.acknowledge("r", 4)
        assert run.events == []
        assert list(manager.events("r", 4)) == []

    asyncio.run(scenario())


def test_acknowledgement_releases_oversized_retention_for_later_critical_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import presentation.run_manager as module

    monkeypatch.setattr(module, "MAX_EVENT_BYTES", 100)
    manager, _, _ = _manager(tmp_path, {}, {})
    run = module._Run(run_id="r", request=RunRequest(resume_id="0123456789abcdef"))
    manager._run = run

    async def scenario() -> None:
        await manager._emit_critical(run, "interrupt", {"blob": "a" * 200})
        manager.acknowledge("r", 1)
        assert run.events == [] and run.acknowledged == 1
        await manager._emit_critical(run, "quality", {"blob": "b" * 200})
        frames = list(manager.events("r", 1))
        assert [seq for seq, _ in frames] == [2]
        assert frames[0][1]["kind"] == "quality"
        assert frames[0][1]["blob"] == "b" * 200
        manager.acknowledge("r", 1)
        assert [event.seq for event in run.events] == [2]

    asyncio.run(scenario())


def test_cancel_completes_with_full_pinned_backlog_without_dropping_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import presentation.run_manager as module

    monkeypatch.setattr(module, "MAX_EVENTS", 1)

    async def hang(payload: Any, config: dict[str, Any]) -> dict[str, Any]:
        await asyncio.sleep(3600)
        return {}

    graph = _Graph({}, {})
    graph.ainvoke = hang  # type: ignore[method-assign]
    manager = RunManager(
        graph_factory=lambda: graph,
        resume_library=_Library(tmp_path / "resume.pdf"),
        output_root=tmp_path,
        llm=_LLM(),
    )

    async def scenario() -> None:
        snapshot = await manager.start(RunRequest(resume_id="0123456789abcdef"))
        run = manager._run
        assert run is not None
        await manager._emit_critical(run, "interrupt", {"blob": "i" * 200})
        # A disconnected client never acknowledges, so ordinary critical delivery is full.
        blocked = asyncio.create_task(manager._emit_critical(run, "quality", {"number": 9}))
        await asyncio.sleep(0)
        assert not blocked.done()
        await asyncio.wait_for(manager.cancel(snapshot.run_id), 0.5)
        assert manager.snapshot(snapshot.run_id).status == "cancelled"
        assert graph.browser.closed is True
        assert [event.kind for event in run.events] == ["interrupt", "done"]
        frames = list(manager.events(snapshot.run_id, 1))
        assert [frame["kind"] for _, frame in frames] == ["interrupt", "done"]
        assert frames[0][1]["blob"] == "i" * 200
        assert frames[1][1]["status"] == "cancelled"
        # A repeated cancel is a no-op instead of deferring behind the full backlog.
        await asyncio.wait_for(manager.cancel(snapshot.run_id), 0.5)
        assert [event.kind for event in run.events] == ["interrupt", "done"]
        assert run.acknowledged == 0 and run.seq == 3
        blocked.cancel()
        with pytest.raises(asyncio.CancelledError):
            await blocked

    asyncio.run(scenario())


def test_failure_closes_browser_while_critical_event_waits_for_ack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import presentation.run_manager as module

    monkeypatch.setattr(module, "MAX_EVENTS", 1)
    manager, graph, _ = _manager(tmp_path, {}, {})
    run = module._Run(run_id="r", request=RunRequest(resume_id="0123456789abcdef"), graph=graph)
    manager._run = run

    async def scenario() -> None:
        await manager._emit_critical(run, "interrupt", {})
        pending = asyncio.create_task(manager._fail(run, RuntimeError("failure")))
        await asyncio.sleep(0)
        assert graph.browser.closed
        assert not pending.done()
        manager.acknowledge("r", 1)
        await asyncio.wait_for(pending, 0.5)

    asyncio.run(scenario())


def test_terminal_paths_close_browser_before_waiting_for_event_capacity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import presentation.run_manager as module

    monkeypatch.setattr(module, "MAX_EVENTS", 1)

    async def scenario(result: Any) -> None:
        manager, graph, _ = _manager(tmp_path, {}, {})
        run = module._Run(run_id="r", request=RunRequest(resume_id="0123456789abcdef"), graph=graph)
        manager._run = run
        await manager._emit_critical(run, "interrupt", {})
        pending = asyncio.create_task(manager._consume(run, result))
        await asyncio.sleep(0)
        assert graph.browser.closed
        assert not pending.done()
        manager.acknowledge("r", 1)
        await asyncio.wait_for(pending, 0.5)

    asyncio.run(scenario(None))
    asyncio.run(scenario({}))


def test_prior_terminal_event_remains_replayable_and_acknowledgeable_after_new_run(tmp_path: Path) -> None:
    async def scenario() -> None:
        manager, _, _ = _manager(tmp_path, {}, {})
        request = RunRequest(resume_id="0123456789abcdef")
        first = await manager.start(request)
        await manager.wait(first.run_id)
        terminal = [(seq, frame) for seq, frame in manager.events(first.run_id) if frame["kind"] == "done"]
        assert terminal
        second = await manager.start(request)
        await manager.wait(second.run_id)
        assert manager.snapshot(first.run_id).status == "done"
        assert [(seq, frame) for seq, frame in manager.events(first.run_id) if frame["kind"] == "done"] == terminal
        manager.acknowledge(first.run_id, terminal[0][0])
        manager.acknowledge(first.run_id, terminal[0][0])
        assert not [frame for _, frame in manager.events(first.run_id) if frame["kind"] == "done"]

    asyncio.run(scenario())


def test_critical_event_waits_at_exact_byte_ceiling(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import presentation.run_manager as module

    manager, _, _ = _manager(tmp_path, {}, {})
    run = module._Run(run_id="r", request=RunRequest(resume_id="0123456789abcdef"))
    manager._run = run

    async def scenario() -> None:
        await manager._emit_critical(run, "error", {"message": "synthetic"})
        monkeypatch.setattr(module, "MAX_CRITICAL_BYTES", module._event_bytes(run.events))
        pending = asyncio.create_task(manager._emit_critical(run, "done", {}))
        await asyncio.sleep(0)
        assert not pending.done()
        manager.acknowledge("r", 1)
        await asyncio.wait_for(pending, 0.5)

    asyncio.run(scenario())


def test_interrupt_view_seq_matches_frame_after_waiting_for_capacity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import presentation.run_manager as module

    monkeypatch.setattr(module, "MAX_EVENTS", 1)
    manager, graph, _ = _manager(tmp_path, {}, {})
    run = module._Run(run_id="r", request=RunRequest(resume_id="0123456789abcdef"), graph=graph)
    manager._run = run

    async def scenario() -> None:
        await manager._emit_critical(run, "quality", {})
        result = {"__interrupt__": [_Interrupt({"stage": "approve_review_job"})]}
        pending = asyncio.create_task(manager._consume(run, result))
        await asyncio.sleep(0)
        assert not pending.done()
        manager._emit(run, "log", {"message": "synthetic"})
        manager.acknowledge("r", 1)
        await asyncio.wait_for(pending, 0.5)
        frame = next(frame for _, frame in manager.events("r") if frame["kind"] == "interrupt")
        assert frame["interrupt"]["seq"] == frame["seq"] == run.pending.view.seq

    asyncio.run(scenario())


def test_unacknowledged_critical_events_across_new_runs_replay_and_backpressure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import presentation.run_manager as module

    monkeypatch.setattr(module, "MAX_EVENTS", 2)

    async def scenario() -> None:
        manager, _, _ = _manager(tmp_path, {}, {})
        request = RunRequest(resume_id="0123456789abcdef")

        # 1. First run completes with an unacknowledged 'done' event (1 pinned event).
        first = await manager.start(request)
        await manager.wait(first.run_id)
        first_seq = next(seq for seq, frame in manager.events(first.run_id) if frame["kind"] == "done")
        assert manager.snapshot(first.run_id).status == "done"

        # 2. Second run starts and completes without conflict despite first run's unacknowledged event.
        second = await manager.start(request)
        await manager.wait(second.run_id)
        second_seq = next(seq for seq, frame in manager.events(second.run_id) if frame["kind"] == "done")
        assert manager.snapshot(second.run_id).status == "done"

        # Pinned critical count is now 2 (MAX_EVENTS).
        # 3. Third run starts successfully (201 response snapshot, status running).
        third = await manager.start(request)
        await asyncio.sleep(0)
        assert manager.snapshot(third.run_id).status == "running"
        # Third run is backpressured at the capacity boundary and cannot emit 'done' yet.
        assert not any(frame["kind"] == "done" for _, frame in manager.events(third.run_id))

        # Replay: critical events from earlier completed runs remain preserved and replayable.
        assert any(frame["kind"] == "done" for _, frame in manager.events(first.run_id))
        assert any(frame["kind"] == "done" for _, frame in manager.events(second.run_id))

        # Repeated acknowledgements: repeated cursor and lower cursor are harmless no-ops.
        manager.acknowledge(first.run_id, first_seq)
        manager.acknowledge(first.run_id, first_seq)
        manager.acknowledge(first.run_id, 0)
        assert not [frame for _, frame in manager.events(first.run_id) if frame["kind"] == "done"]

        # Acknowledging first run freed capacity; third run unblocks and completes with 'done'.
        await asyncio.wait_for(manager.wait(third.run_id), 0.5)
        assert manager.snapshot(third.run_id).status == "done"
        third_seq = next(seq for seq, frame in manager.events(third.run_id) if frame["kind"] == "done")

        # Second run's unacknowledged critical event is still preserved until acknowledged.
        assert any(frame["kind"] == "done" for _, frame in manager.events(second.run_id))
        manager.acknowledge(second.run_id, second_seq)
        assert not [frame for _, frame in manager.events(second.run_id) if frame["kind"] == "done"]

        # Third run's critical event is acknowledged and removed.
        manager.acknowledge(third.run_id, third_seq)
        assert not [frame for _, frame in manager.events(third.run_id) if frame["kind"] == "done"]

    asyncio.run(scenario())


def test_prior_run_ack_releases_global_critical_capacity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import presentation.run_manager as module

    monkeypatch.setattr(module, "MAX_EVENTS", 1)

    async def scenario() -> None:
        manager, _, _ = _manager(tmp_path, {}, {})
        request = RunRequest(resume_id="0123456789abcdef")
        first = await manager.start(request)
        await manager.wait(first.run_id)
        first_seq = next(seq for seq, frame in manager.events(first.run_id) if frame["kind"] == "done")
        second = await manager.start(request)
        await asyncio.sleep(0)
        assert manager.snapshot(second.run_id).status == "running"
        assert not any(frame["kind"] == "done" for _, frame in manager.events(second.run_id))
        manager.acknowledge(first.run_id, first_seq)
        await asyncio.wait_for(manager.wait(second.run_id), 0.5)
        assert manager.snapshot(second.run_id).status == "done"

    asyncio.run(scenario())


def test_preflight_checks_deduplicated_required_models_and_falls_back(tmp_path: Path) -> None:
    class ModelAwareLLM(_LLM):
        def __init__(self) -> None:
            super().__init__()
            self.checked_models: tuple[str, ...] | None = None

        def model_name(self, env_key: str) -> str:
            return {"MODEL_EXTRACT": "qwen3:14b", "MODEL_WRITER": "qwen3:14b", "MODEL_FORM": "qwen3:8b"}[env_key]

        def check_health(self, required_models: tuple[str, ...] = ()) -> tuple[bool, str]:
            self.checked_models = tuple(required_models)
            return True, "ready password=hunter2-secret"

    aware = ModelAwareLLM()
    manager = RunManager(
        graph_factory=lambda: _Graph({}, {}),
        resume_library=_Library(tmp_path / "r.pdf"),
        output_root=tmp_path,
        llm=aware,
    )
    info = manager.preflight()
    assert info["ollama"] is True
    assert aware.checked_models == ("qwen3:14b", "qwen3:8b")
    assert info["models"]["MODEL_EXTRACT"] == "qwen3:14b"
    assert info["models"]["MODEL_FORM"] == "qwen3:8b"
    assert "hunter2" not in info["ollama_detail"]

    class ZeroArgStubLLM(_LLM):
        def check_health(self) -> tuple[bool, str]:
            return True, "stub ok"

    stub_manager = RunManager(
        graph_factory=lambda: _Graph({}, {}),
        resume_library=_Library(tmp_path / "r.pdf"),
        output_root=tmp_path,
        llm=ZeroArgStubLLM(),
    )
    stub_info = stub_manager.preflight()
    assert stub_info["ollama"] is True
    assert stub_info["ollama_detail"] == "stub ok"


def test_maintenance_clean_and_reset_preserve_records_and_conflict_when_active(tmp_path: Path) -> None:
    from persistence.candidate_store import JsonCandidateStore
    from presentation.composition import clean_cache_files

    cache_dir = tmp_path / ".cache"
    data_dir = tmp_path / "data"
    cache_dir.mkdir()
    data_dir.mkdir()
    (cache_dir / "extract.json").write_text("{}", encoding="utf-8")
    (data_dir / "job_agent.db").write_text("legacy", encoding="utf-8")
    (data_dir / "job_agent.db-wal").write_text("legacy", encoding="utf-8")
    applications = data_dir / "applications.json"
    applications.write_text('{"applied": ["https://example.test/1"]}', encoding="utf-8")
    candidates_path = data_dir / "candidates.json"
    candidates_path.write_text('{"profiles": {"abc": {}}}', encoding="utf-8")
    candidate_store = JsonCandidateStore(candidates_path)

    manager = RunManager(
        graph_factory=lambda: _Graph(_first(tmp_path), {"processed_count": 1, "job_results": []}),
        resume_library=_Library(tmp_path / "r.pdf"),
        output_root=tmp_path / "output",
        llm=_LLM(),
        clean_cache_fn=lambda: clean_cache_files(cache_dir, data_dir),
        reset_candidate_fn=candidate_store.clear,
    )

    cleaned = manager.clean_cache()
    assert cleaned.cleaned is True and cleaned.candidate_reset is False
    assert cache_dir.is_dir() and list(cache_dir.iterdir()) == []
    assert not (data_dir / "job_agent.db").exists()
    assert not (data_dir / "job_agent.db-wal").exists()
    assert applications.is_file()
    assert candidates_path.is_file() and "abc" in candidates_path.read_text(encoding="utf-8")

    (cache_dir / "extract2.json").write_text("{}", encoding="utf-8")
    reset = manager.reset_candidate()
    assert reset.cleaned is True and reset.candidate_reset is True
    assert list(cache_dir.iterdir()) == []
    assert applications.is_file()
    assert "abc" not in (candidates_path.read_text(encoding="utf-8") if candidates_path.exists() else "")

    async def scenario() -> None:
        snap = await manager.start(RunRequest(resume_id="0123456789abcdef"))
        await manager.wait(snap.run_id)
        assert manager.snapshot(snap.run_id).status == "waiting"
        with pytest.raises(RunConflict):
            manager.clean_cache()
        with pytest.raises(RunConflict):
            manager.reset_candidate()
        await manager.shutdown()
        assert manager.snapshot(snap.run_id).status == "cancelled"
        assert manager.clean_cache().cleaned is True

    asyncio.run(scenario())


def test_shutdown_cancels_running_and_waiting_runs_and_closes_browser(tmp_path: Path) -> None:
    async def hang(payload: Any, config: dict[str, Any]) -> dict[str, Any]:
        await asyncio.sleep(3600)
        return {}

    graph = _Graph({}, {})
    graph.ainvoke = hang  # type: ignore[method-assign]
    manager = RunManager(
        graph_factory=lambda: graph,
        resume_library=_Library(tmp_path / "r.pdf"),
        output_root=tmp_path,
        llm=_LLM(),
    )

    async def scenario() -> None:
        await manager.shutdown()  # idle no-op
        snap = await manager.start(RunRequest(resume_id="0123456789abcdef"))
        assert manager.snapshot(snap.run_id).status == "running"
        await manager.shutdown()
        assert manager.snapshot(snap.run_id).status == "cancelled"
        assert graph.browser.closed is True

    asyncio.run(scenario())


def test_graph_with_browser_forwards_astream_and_ainvoke() -> None:
    from presentation.composition import _GraphWithBrowser

    class Upstream:
        def __init__(self) -> None:
            self.modes: list[Any] = []

        async def ainvoke(self, payload: Any, config: dict[str, Any]) -> dict[str, Any]:
            return {"ok": True, "payload": payload}

        async def astream(self, payload: Any, config: dict[str, Any], *, stream_mode: Any = None) -> Any:
            self.modes.append(stream_mode)
            yield ("values", {"step": 1})
            yield ("custom", {"retry_attempt": 1})

    upstream = Upstream()
    browser = _Browser()
    wrapped = _GraphWithBrowser(upstream, browser)

    async def scenario() -> None:
        assert wrapped.browser is browser
        invoked = await wrapped.ainvoke({"a": 1}, {})
        assert invoked == {"ok": True, "payload": {"a": 1}}
        chunks = [chunk async for chunk in wrapped.astream({"a": 1}, {}, stream_mode=["values", "custom"])]
        assert chunks == [("values", {"step": 1}), ("custom", {"retry_attempt": 1})]
        assert upstream.modes == [["values", "custom"]]

    asyncio.run(scenario())


def test_job_summaries_error_message_and_wait_for_update(tmp_path: Path) -> None:
    from types import SimpleNamespace

    import presentation.run_manager as module

    manager, _, _ = _manager(tmp_path, {}, {})
    run = module._Run(run_id="r", request=RunRequest(resume_id="0123456789abcdef"))
    manager._run = run

    job = SimpleNamespace(company="Cedar Labs", title="Data Analyst", job_url="https://example.test/job")
    ranked = SimpleNamespace(job=job, canonical_url=job.job_url, fit_score=91)
    pkg = _package(tmp_path)
    pkg.warnings = ["Trimmed extra bullet"]

    async def scenario() -> None:
        # Timeout when idle and event unset
        assert await manager.wait_for_update("r", timeout=0.02) is False

        # Event wakeup on _emit
        waiter = asyncio.create_task(manager.wait_for_update("r", timeout=2.0))
        await asyncio.sleep(0)
        assert not waiter.done()
        manager._emit(run, "progress", {"step": 1})
        assert await asyncio.wait_for(waiter, timeout=0.5) is True

        # Track package summary then transition to applied
        await manager._sync(run, {"job_results": [ranked], "current_ranked": ranked, "current_package": pkg})
        await manager._sync(
            run,
            {"job_results": [], "current_ranked": None, "current_package": None, "applied_urls": [job.job_url]},
        )
        snap = manager.snapshot("r")
        assert len(snap.job_summaries) == 1
        summary = snap.job_summaries[0]
        assert summary.company == "Cedar Labs"
        assert summary.title == "Data Analyst"
        assert summary.fit_score == 91
        assert summary.decision == "applied"
        assert summary.audit_passed is True
        assert summary.page_count == 1
        assert summary.quality_score == pkg.quality.quality_score
        assert summary.warnings == ["Trimmed extra bullet"]

        # Redacted, <=300-char error_message on failure
        await manager._fail(run, RuntimeError("password=hunter2-secret " + "x" * 400))
        failed = manager.snapshot("r")
        assert failed.status == "failed"
        assert "hunter2" not in failed.error_message
        assert "[REDACTED]" in failed.error_message
        assert len(failed.error_message) <= 300

    asyncio.run(scenario())


def test_redact_payload_recurses_into_lists_of_dicts_and_nested_sequences(tmp_path: Path) -> None:
    import presentation.run_manager as module

    manager, _, _ = _manager(tmp_path, {}, {})
    run = module._Run(run_id="r", request=RunRequest(resume_id="0123456789abcdef"))
    manager._run = run

    payload = {
        "job_summaries": [
            {
                "company": "Cedar Labs",
                "title": "Analyst",
                "warnings": ["Bearer super-secret-token-123", ("password=hunter2-nested",)],
            }
        ],
        "queue": [{"title": "ya29.a0AfH6SMC_leaked_token"}],
        "nested": [[{"detail": "api_key=sk-secret-999"}]],
    }

    async def scenario() -> None:
        await manager._emit_critical(run, "done", payload)
        frames = [frame for _, frame in manager.events("r") if frame["kind"] == "done"]
        assert len(frames) == 1
        serialized = str(frames[0])
        for leaked in ("super-secret-token-123", "hunter2-nested", "ya29.a0AfH6SMC_leaked_token", "sk-secret-999"):
            assert leaked not in serialized
        assert frames[0]["job_summaries"][0]["warnings"][0] == "Bearer [REDACTED]"
        assert frames[0]["job_summaries"][0]["warnings"][1] == ["password=[REDACTED]"]
        assert frames[0]["queue"][0]["title"] == "[REDACTED]"
        assert frames[0]["nested"][0][0]["detail"] == "api_key=[REDACTED]"

    asyncio.run(scenario())


def test_sync_sanitizes_untrusted_current_job_url_and_fields(tmp_path: Path) -> None:
    from types import SimpleNamespace

    import presentation.run_manager as module

    manager, _, _ = _manager(tmp_path, {}, {})
    run = module._Run(run_id="r", request=RunRequest(resume_id="0123456789abcdef"))
    manager._run = run
    malicious_job = SimpleNamespace(
        company="  Evil\nCorp  " + ("X" * 250),
        title="  Staff\tEngineer  ",
        job_url="javascript:alert(document.cookie)",
    )
    ranked = SimpleNamespace(job=malicious_job, canonical_url="javascript:alert(document.cookie)", fit_score=50)

    asyncio.run(manager._sync(run, {"current_ranked": ranked}))
    snap = manager.snapshot("r")
    assert snap.current is not None
    assert snap.current.job_url == ""
    assert "\n" not in snap.current.company and len(snap.current.company) == 200
    assert snap.current.title == "Staff Engineer"
