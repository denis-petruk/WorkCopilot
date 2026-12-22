"""The compiled run graph behind ``run_pipeline``: assembly, checkpoint storage and the driver.

The nodes live beside this file, grouped by what they do:

- ``posting_nodes``: fetch_page, score_posting, rank
- ``document_nodes``: tailor, doc_review
- ``form_nodes``: form, form_fill, captcha, final_review, submit
- ``record_nodes``: record, report
- ``resolve_nodes``: resolve

Graph state carries keys and counters only (``run_edges.RunState``); routing is the pure functions there.
Only this file and the node files that pause for a person import LangGraph.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import sqlite3
import threading
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command

from job_automation.forms.ports import PageError
from job_automation.jobs.application.pipeline import (
    GREENHOUSE_CANDIDATE_LIMIT,
    NEXT_STEPS,
    PAGE_SIZE,
    Batches,
    PipelinePorts,
    RunReport,
    Stopped,
)
from job_automation.jobs.ports import InterruptHandler
from job_automation.orchestration.document_nodes import DocumentNodes
from job_automation.orchestration.form_nodes import FormNodes
from job_automation.orchestration.posting_nodes import PostingNodes
from job_automation.orchestration.record_nodes import RecordNodes
from job_automation.orchestration.resolve_nodes import ResolveNodes
from job_automation.orchestration.run_artifacts import ArtifactMismatch
from job_automation.orchestration.run_context import (
    MODEL_UNAVAILABLE,
    NoRunLoop,
    ParkNode,
    RunContext,
    ScratchSession,
    report_failure,
)
from job_automation.orchestration.run_context import park_reason as _park_reason
from job_automation.orchestration.run_edges import (
    GRAPH_VERSION,
    RunState,
    recursion_limit,
    route_after_captcha,
    route_after_doc_review,
    route_after_fetch,
    route_after_form,
    route_after_form_fill,
    route_after_record,
    route_after_resolve,
    route_after_score,
    route_after_tailor,
)
from job_automation.orchestration.run_report import build_report, search_stats_of
from job_automation.orchestration.run_resume import rehydrate
from job_automation.orchestration.run_tailoring import gated_tailor, owner_revise
from job_automation.shared.errors import DomainError, error_text
from job_automation.shared.llm import LLMUnavailable


def _compile(
    ports: PipelinePorts, max_requests: int, backoff: float, checkpointer: BaseCheckpointSaver[Any] | None
) -> tuple[CompiledStateGraph[Any, Any, Any, Any], RunContext]:
    """Wire the nodes and the edges. The node names are part of saved checkpoints: do not rename them."""
    batches = Batches(ports.search, ports.query, max_requests=max_requests, backoff=backoff, sleep=ports.sleep)
    run = RunContext(ports, batches, ports.session or ScratchSession(), max_requests)
    run.base_calls = ports.dispatched_calls() if ports.dispatched_calls else 0
    posting, documents, form = PostingNodes(run), DocumentNodes(run), FormNodes(run)
    outcome, resolve = RecordNodes(run), ResolveNodes(run)

    builder = StateGraph(RunState)
    builder.add_node("fetch_page", posting.fetch_page)
    builder.add_node("score_posting", posting.score_posting)
    builder.add_node("rank", posting.rank)
    builder.add_node("tailor", documents.tailor)
    builder.add_node("doc_review", documents.doc_review)
    builder.add_node("form", form.form)
    builder.add_node("form_fill", form.form_fill)
    builder.add_node("captcha", form.captcha)
    builder.add_node("final_review", form.final_review)
    builder.add_node("submit", form.submit)
    builder.add_node("record", outcome.record)
    builder.add_node("resolve", resolve.resolve)
    builder.add_node("report", outcome.report)
    builder.add_edge(START, "fetch_page")
    builder.add_conditional_edges("fetch_page", route_after_fetch, ["score_posting", "report", "resolve"])
    builder.add_conditional_edges(
        "score_posting", route_after_score, ["score_posting", "fetch_page", "rank", "report"]
    )
    builder.add_edge("rank", "tailor")
    if ports.max_postings is None or ports.form_steps is not None:  # a bounded form run reviews and fills
        builder.add_conditional_edges("tailor", route_after_tailor, ["form", "doc_review", "record", "report"])
    else:
        builder.add_edge("tailor", "record")
    builder.add_conditional_edges("doc_review", route_after_doc_review, ["doc_review", "form_fill", "record"])
    builder.add_conditional_edges(
        "form_fill", route_after_form_fill, ["captcha", "final_review", "submit", "record", "resolve"]
    )
    builder.add_conditional_edges("resolve", route_after_resolve, ["doc_review", "form_fill", "report"])
    builder.add_conditional_edges("captcha", route_after_captcha, ["form_fill", "record"])
    builder.add_edge("final_review", "record")
    builder.add_edge("submit", "record")
    builder.add_conditional_edges("form", route_after_form, ["report", "record"])
    builder.add_conditional_edges("record", route_after_record, ["tailor", "fetch_page", "resolve", "report"])
    builder.add_edge("report", END)
    return builder.compile(checkpointer=checkpointer or InMemorySaver()), run


def _initial_state(
    run_id: str,
    *,
    interactive: bool = False,
    max_postings: int = 1,
    form_sites: frozenset[str] | None = None,
    no_submit: bool = False,
) -> RunState:
    return {
        "form_sites": None if form_sites is None else sorted(form_sites),
        "no_submit": no_submit,
        "interactive": interactive,
        "run_max_postings": max_postings,
        "graph_version": GRAPH_VERSION,
        "run_id": run_id,
        "page_offset": 0,
        "requests_used": 0,
        "batch_ref": None,
        "batch": [],
        "batch_index": 0,
        "postings": {},
        "ranked": [],
        "tailored_count": 0,
        "current": None,
        "gate": None,
        "hard_flags": [],
        "docs": {},
        "cursor": None,
        "review_rounds": 0,
        "doc_revisions": 0,
        "last_decision": None,
        "resolve_queue": [],
        "resolve_mode": "off",
        "resolve_rounds": 0,
        "outcomes": [],
        "calls": 0,
        "stopped": None,
        "error": None,
    }


def _pending(graph: CompiledStateGraph[Any, Any, Any, Any], config: Any) -> Any:
    """The payload of the interrupt the graph is waiting on, or None when the run has ended."""
    for task in graph.get_state(config).tasks:
        if task.interrupts:
            return task.interrupts[0].value
    return None


def _drain(
    graph: CompiledStateGraph[Any, Any, Any, Any],
    config: Any,
    run_id: str,
    run: RunContext,
    handler: InterruptHandler | None,
    abandoned: threading.Event,
    *,
    resuming: bool = False,
) -> None:
    """Stream the graph; each pending interrupt goes to the handler and its answer resumes the run.

    A resumed run starts from its checkpoint (``None`` re-runs the pending node) instead of a fresh state.
    """
    work: Any = None if resuming else _initial_state(
        run_id,
        interactive=handler is not None and run.ports.form_steps is not None,
        max_postings=run.ports.run_max_postings,
        form_sites=run.ports.form_sites,
        no_submit=run.ports.no_submit,
    )
    if resuming and run.ports.no_submit:
        # Keep the tighter policy in the checkpoint if this run is interrupted again.
        work = Command(update={"no_submit": True})
    while True:
        for _ in graph.stream(work, config, stream_mode="values", durability="sync"):
            pass
        payload = _pending(graph, config)
        if payload is None:
            return
        if handler is None:  # nobody can answer: the run stays paused and its checkpoint is kept
            run.stopped, run.step = "paused", "form"
            return
        try:
            answer = handler(payload)
        except KeyboardInterrupt:  # Ctrl-C at a review: the checkpoint stays, the run can be resumed
            abandoned.set()
            run.stopped, run.step = "paused", "form"
            return
        if abandoned.is_set():  # the user interrupted the run: a late answer never resumes the graph
            return
        work = Command(resume=answer)


def _settle_if_open(
    loop: asyncio.AbstractEventLoop, settle: Callable[[BaseException | None], None], error: BaseException | None
) -> None:
    try:
        loop.call_soon_threadsafe(settle, error)
    except RuntimeError:  # the run was interrupted and its loop is gone: nobody is waiting
        pass


async def _in_daemon_thread(work: Callable[[], None]) -> None:
    """Run a blocking graph segment in a daemon thread and await it (the graph is synchronous, as SqliteSaver needs)."""
    loop = asyncio.get_running_loop()
    done: asyncio.Future[None] = loop.create_future()

    def settle(error: BaseException | None) -> None:
        if done.cancelled():
            return
        if error is None:
            done.set_result(None)
        else:
            done.set_exception(error)

    def target() -> None:
        try:
            work()
        except BaseException as exc:  # handed to the awaiting facade, which decides what to do
            _settle_if_open(loop, settle, exc)
        else:
            _settle_if_open(loop, settle, None)

    threading.Thread(target=target, daemon=True, name="run-graph").start()
    while not done.done():  # wake regularly so a Ctrl-C delivered to the main thread is seen at once
        await asyncio.wait({done}, timeout=_POLL_SECONDS)
    await done


_POLL_SECONDS = 0.1


KEEP_THREADS = 20  # unfinished run threads kept in the checkpoint file; the oldest are pruned at the start
_RESTART_NODES = frozenset({"captcha", "final_review", "submit"})  # nodes that need the live page


def open_sqlite_checkpointer(path: Path) -> SqliteSaver:
    """The run-state checkpointer: the file is created 0600 before SQLite opens it; no WAL sidecar surprises."""
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    os.close(descriptor)
    os.chmod(path, 0o600)
    connection = sqlite3.connect(path, check_same_thread=False)
    connection.execute("PRAGMA busy_timeout = 5000")
    return SqliteSaver(connection)


def _threads(checkpointer: BaseCheckpointSaver[Any], limit: int | None) -> list[str]:
    """Run ids with a stored checkpoint, newest first (``limit`` counts checkpoints; None reads them all)."""
    found: list[str] = []
    for item in checkpointer.list(None, limit=limit):
        thread = str(item.config["configurable"]["thread_id"])
        if thread not in found:
            found.append(thread)
    return found


def latest_unfinished(checkpointer: BaseCheckpointSaver[Any], *, limit: int = 50) -> str | None:
    """The newest run with a stored checkpoint: clean finishes delete theirs, so what is left is unfinished."""
    threads = _threads(checkpointer, limit)
    return threads[0] if threads else None


def _prune(checkpointer: BaseCheckpointSaver[Any]) -> None:
    for thread in _threads(checkpointer, None)[KEEP_THREADS:]:  # by distinct thread, however many checkpoints each has
        checkpointer.delete_thread(thread)


def _ended(
    ports: PipelinePorts, run_id: str, stopped: Stopped, *, error: str = "", next_step: str
) -> RunReport:
    """A report for a run that ended before the graph ran; the run's resources are released."""
    ports.close()
    return RunReport(
        run_id=run_id, last_step="search", stopped=stopped, error=error, next_step=next_step,
        search=search_stats_of(ports),
    )  # fmt: skip


def _refused(ports: PipelinePorts, stopped: Stopped, code: str, text: str) -> RunReport:
    """A report for a run that never started (locked, nothing to resume, incompatible checkpoint)."""
    return _ended(ports, ports.run_id, stopped, error=code, next_step=f"{code}: {text}")


@contextlib.contextmanager
def _run_lock(ports: PipelinePorts) -> Iterator[bool]:
    """Hold the one-run-at-a-time lock for the block; False when another run or resume has it."""
    lease = ports.run_lock.try_acquire() if ports.run_lock is not None else None
    try:
        yield ports.run_lock is None or lease is not None
    finally:
        if lease is not None:
            lease.release()


def _locked(ports: PipelinePorts) -> RunReport:
    return _refused(ports, "error", "run:locked", "another run or resume is active; wait for it to finish.")


def _run_config(ports: PipelinePorts, max_requests: int, thread: str) -> Any:
    return {"configurable": {"thread_id": thread}, "recursion_limit": _step_limit(ports, max_requests)}


def _drop_thread(saver: Any, thread: str) -> None:
    with contextlib.suppress(sqlite3.Error, OSError):
        saver.delete_thread(thread)


async def _execute(
    ports: PipelinePorts, graph: CompiledStateGraph[Any, Any, Any, Any], run: RunContext, config: Any, *, resuming: bool
) -> RunReport:
    """Drive the graph on a daemon thread and turn its end, Ctrl-C or typed error into the report."""
    run.loop = asyncio.get_running_loop()
    abandoned = threading.Event()
    clean = False
    try:
        await _in_daemon_thread(
            lambda: _drain(graph, config, ports.run_id, run, ports.interrupts, abandoned, resuming=resuming)
        )
        clean = run.stopped != "paused"
    except (asyncio.CancelledError, KeyboardInterrupt):  # a real Ctrl-C reaches the main thread, not the prompt's
        abandoned.set()
        run.stopped, run.step = "paused", "form"
        task = asyncio.current_task()
        if task is not None:
            while task.cancelling():
                task.uncancel()
    except GraphRecursionError as exc:  # the graph ran past its step budget (a typed error)
        report_failure(ports, run, exc)
        run.stopped, run.error = "error", "run:graph_limit"
        run.fail(exc)
    except (DomainError, ValueError, OSError, PageError) as exc:  # stop; the posting stays unrecorded. Bugs propagate.
        report_failure(ports, run, exc)  # before fail(), which clears the active posting
        run.stopped, run.error = "error", error_text(exc)
        if isinstance(exc, LLMUnavailable):
            run.error, run.next_step = MODEL_UNAVAILABLE, NEXT_STEPS["model_unavailable"]
        run.fail(exc)  # the tailored posting in progress is recorded failed; the report keeps every outcome
    except Exception as exc:  # an unexpected bug: recorded for the run diary, then re-raised unchanged
        report_failure(ports, run, exc)
        raise
    finally:
        if clean and ports.checkpointer is not None:  # a clean finish leaves nothing to resume
            _drop_thread(ports.checkpointer, ports.run_id)
        ports.close()
        if ports.session is None:
            run.session.close()
    if run.stopped == "paused" and ports.checkpointer is None:
        run.next_step = "Session closed without a saved checkpoint. Start again to continue."
    report = build_report(run, run.batches.requests)
    ports.write("", "report.json", report.model_dump(mode="json"))
    return report


_RESOLVE_STEPS = 24  # load, review revisions, three question rounds, each with a refill, and the record


def _step_limit(ports: PipelinePorts, max_requests: int) -> int:
    # The public board provider scores its entire bounded pool in a single request.
    if ports.query.greenhouse_board:
        limit = recursion_limit(1, ports.run_max_postings, batch_size=GREENHOUSE_CANDIDATE_LIMIT)
    else:
        limit = recursion_limit(max_requests, ports.run_max_postings, batch_size=PAGE_SIZE)
    if ports.resolver is None or ports.outcomes is None:
        return limit
    # every parked posting can be resolved in this run: earlier ones and those this run may park
    return limit + _RESOLVE_STEPS * (len(ports.outcomes.parked()) + ports.run_max_postings)


async def run_graph_pipeline(ports: PipelinePorts, *, max_requests: int, backoff: float) -> RunReport:
    """One bounded batch through the compiled graph; the report is built from the run's own progress."""
    if ports.cache is not None and not ports.prompt_version:
        raise ValueError("a job model cache needs a prompt_version")
    with _run_lock(ports) as free:  # one run or resume at a time
        if not free:
            return _locked(ports)
        if ports.checkpointer is not None:
            _prune(ports.checkpointer)  # type: ignore[arg-type]
        graph, run = _compile(ports, max_requests, backoff, ports.checkpointer)  # type: ignore[arg-type]
        config = _run_config(ports, max_requests, ports.run_id)
        return await _execute(ports, graph, run, config, resuming=False)


def _only_stale_selection(ports: PipelinePorts, snapshot: Any) -> bool:
    """The run waits at resolve_select but no parked posting is left (the queued one is recorded
    failed/artifact_mismatch)."""
    return (
        ports.outcomes is not None
        and "resolve" in snapshot.next
        and snapshot.values.get("resolve_mode") == "select"
        and snapshot.values.get("current") is None
        and not ports.outcomes.parked()
    )


def _restore(run: RunContext, snapshot: Any, saver: Any, target: str) -> RunReport | None:
    """Reload what the process held; None on success, else the report of the failed resume."""
    ports = run.ports
    try:
        rehydrate(run, snapshot.values)
    except (DomainError, ValueError, OSError) as exc:
        run.fail(exc)  # the posting being restored is recorded failed (artifact_mismatch), not retried
        if isinstance(exc, ArtifactMismatch):
            _drop_thread(saver, target)  # the thread ends: a later --resume does not error on it again
        return _ended(ports, target, "error", error=error_text(exc), next_step=NEXT_STEPS["error"])
    return None


async def _resume(
    ports: PipelinePorts, saver: Any, target: str, *, max_requests: int, backoff: float
) -> RunReport:
    graph, run = _compile(ports, max_requests, backoff, saver)
    config = _run_config(ports, max_requests, target)
    snapshot = graph.get_state(config)
    if not snapshot.values:
        return _refused(ports, "no_postings", "run:no_unfinished", "there is no unfinished run to resume.")
    if snapshot.values.get("graph_version") != GRAPH_VERSION:  # fail-closed: the topology changed
        return _refused(
            ports, "no_postings", "run:resume_incompatible", "the run was saved by another version; run again."
        )
    if _only_stale_selection(ports, snapshot):  # nothing is filled or clicked; the stale thread ends
        _drop_thread(saver, target)
        return _ended(ports, target, "no_postings", next_step=NEXT_STEPS["no_postings"])
    if (failed := _restore(run, snapshot, saver, target)) is not None:
        return failed
    current = snapshot.values["current"]
    if current is not None and set(snapshot.next) & _RESTART_NODES and run.session.page(current) is None:
        # the live page is gone after a restart: reset the cursor and go back through the form fill
        graph.update_state(config, {"cursor": None, "last_decision": "approve"}, as_node="doc_review")
    return await _execute(ports, graph, run, config, resuming=True)


async def resume_graph_pipeline(
    ports: PipelinePorts, *, run_id: str | None, max_requests: int = 3, backoff: float = 0.0
) -> RunReport:
    """Continue an unfinished run from its checkpoint; the pending node runs again with the recorded documents."""
    with _run_lock(ports) as free:
        if not free:
            return _locked(ports)
        saver: Any = ports.checkpointer
        target = None if saver is None else (run_id or latest_unfinished(saver))
        if saver is None or target is None:
            return _refused(ports, "no_postings", "run:no_unfinished", "there is no unfinished run to resume.")
        return await _resume(replace(ports, run_id=target), saver, target, max_requests=max_requests, backoff=backoff)


__all__ = [
    "MODEL_UNAVAILABLE", "ArtifactMismatch", "NoRunLoop", "ParkNode", "_park_reason", "gated_tailor",
    "latest_unfinished", "open_sqlite_checkpointer", "owner_revise", "resume_graph_pipeline", "run_graph_pipeline",
]  # fmt: skip
