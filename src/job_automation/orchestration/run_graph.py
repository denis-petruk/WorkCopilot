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
import threading
from collections.abc import Callable
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver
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
    RunContext,
    ScratchSession,
    report_failure,
)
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
from job_automation.orchestration.run_report import build_report
from job_automation.orchestration.run_tailoring import gated_tailor, owner_revise
from job_automation.shared.errors import DomainError, error_text
from job_automation.shared.llm import LLMUnavailable


def _compile(
    ports: PipelinePorts, max_requests: int, backoff: float
) -> tuple[CompiledStateGraph[Any, Any, Any, Any], RunContext]:
    """Wire the nodes and the edges."""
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
    builder.add_conditional_edges("tailor", route_after_tailor, ["form", "doc_review", "record", "report"])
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
    return builder.compile(checkpointer=InMemorySaver()), run  # the run lives only as long as this process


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
) -> None:
    """Stream the graph; each pending interrupt goes to the handler and its answer resumes the run."""
    work: Any = _initial_state(
        run_id,
        interactive=handler is not None and run.ports.form_steps is not None,
        max_postings=run.ports.run_max_postings,
        form_sites=run.ports.form_sites,
        no_submit=run.ports.no_submit,
    )
    while True:
        for _ in graph.stream(work, config, stream_mode="values", durability="sync"):
            pass
        payload = _pending(graph, config)
        if payload is None:
            return
        if handler is None:  # nobody can answer: the run stays paused
            run.stopped, run.step = "paused", "form"
            return
        try:
            answer = handler(payload)
        except KeyboardInterrupt:  # Ctrl-C at a review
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
    """Run a blocking graph segment in a daemon thread and await it (the graph is synchronous)."""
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


def _run_config(ports: PipelinePorts, max_requests: int, thread: str) -> Any:
    return {"configurable": {"thread_id": thread}, "recursion_limit": _step_limit(ports, max_requests)}


async def _execute(
    ports: PipelinePorts, graph: CompiledStateGraph[Any, Any, Any, Any], run: RunContext, config: Any
) -> RunReport:
    """Drive the graph on a daemon thread and turn its end, Ctrl-C or typed error into the report."""
    run.loop = asyncio.get_running_loop()
    abandoned = threading.Event()
    try:
        await _in_daemon_thread(lambda: _drain(graph, config, ports.run_id, run, ports.interrupts, abandoned))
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
        ports.close()
        if ports.session is None:
            run.session.close()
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
    graph, run = _compile(ports, max_requests, backoff)
    return await _execute(ports, graph, run, _run_config(ports, max_requests, ports.run_id))


__all__ = ["MODEL_UNAVAILABLE", "ArtifactMismatch", "NoRunLoop", "gated_tailor", "owner_revise", "run_graph_pipeline"]
