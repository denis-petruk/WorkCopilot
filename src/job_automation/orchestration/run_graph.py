"""One round of the search as a graph::

    search -> match (each posting) -> write -> approve* -> fill -> hand_over* -> record -> write (the next best) ...

``*`` is an interrupt: the graph stops there until the owner has answered. A step that cannot be done goes straight
to ``record`` with its reason. Nothing is resumed after a restart: a job in progress starts over, and one that
reached Submit is never offered again.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine, Mapping
from typing import Any, Protocol

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command

from job_automation.orchestration.document_nodes import approve, write
from job_automation.orchestration.form_nodes import fill, hand_over, record
from job_automation.orchestration.posting_nodes import match, search
from job_automation.orchestration.run_context import RunContext, error_code
from job_automation.orchestration.run_edges import (
    RunState,
    after_approve,
    after_fill,
    after_match,
    after_record,
    after_search,
    after_write,
)
from job_automation.orchestration.run_ports import RunPorts, RunReport
from job_automation.shared.errors import DomainError
from job_automation.shared.llm import LLMUnavailable
from job_automation.shared.llm_trace import run_trace

_START: RunState = {"queue": [], "ranked": [], "answer": None, "rewrites": 0, "recheck": [], "outcome": None}
_MAX_STEPS = 1000  # far above what one page of postings can take


Node = Callable[[RunContext, RunState], Coroutine[Any, Any, Mapping[str, Any]]]
_NODES: tuple[Node, ...] = (search, match, write, approve, fill, hand_over, record)


class _Step(Protocol):
    """What LangGraph takes as a node."""

    async def __call__(self, state: RunState) -> Mapping[str, Any]: ...


def _traced(run: RunContext, name: str, node: Node) -> _Step:
    """The model calls of a step are traced under its name and this run."""
    async def step(state: RunState) -> Mapping[str, Any]:
        with run_trace(name, run.ports.run_id):
            return await node(run, state)

    return step


def build_graph(run: RunContext) -> CompiledStateGraph[Any, Any, Any, Any]:
    graph = StateGraph(RunState)
    for node in _NODES:
        graph.add_node(node.__name__, _traced(run, node.__name__, node))
    graph.add_edge(START, "search")
    graph.add_conditional_edges("search", after_search)
    graph.add_conditional_edges("match", after_match)
    graph.add_conditional_edges("write", after_write)
    graph.add_conditional_edges("approve", after_approve)
    graph.add_conditional_edges("fill", after_fill)
    graph.add_edge("hand_over", "record")
    graph.add_conditional_edges("record", after_record)
    return graph.compile(checkpointer=InMemorySaver())  # the run lives only as long as this process


async def _ask_owner(run: RunContext, stop: dict[str, Any]) -> Any:
    """Put one of the two stops to the owner and return the answer the graph resumes with."""
    person, job, documents = run.ports.person, run.job, run.documents
    assert job is not None and documents is not None
    if stop["stop"] == "approve":
        return await person.approve(job, documents, rewrites_left=stop["rewrites_left"])
    said_sent = await person.hand_over(job, stop["recheck"], run.submitted)
    return said_sent or await run.submitted()  # the page has the last word: never apply twice


async def _drive(run: RunContext) -> None:
    graph = build_graph(run)
    config: Any = {"configurable": {"thread_id": run.ports.run_id}, "recursion_limit": _MAX_STEPS}
    work: Any = _START
    while True:
        state = await graph.ainvoke(work, config)
        if not (stops := state.get("__interrupt__")):
            return
        work = Command(resume=await _ask_owner(run, stops[0].value))


async def run_round(ports: RunPorts) -> RunReport:
    """Run the graph to its end. Cancelling the task stops it at any point; a form left at Submit stays recorded."""
    run = RunContext(ports)
    try:
        await _drive(run)
    except asyncio.CancelledError:
        if (item := run.handed_over) is not None:
            if await run.submitted():
                run.persist(item, "applied", "OWNER_SUBMITTED")
                run.say("submitted", "You sent it.", item)
            else:
                run.say("waiting", "Stopped before it was clear if you sent this one. It won’t come up again.", item)
        raise
    except LLMUnavailable as exc:
        return RunReport("model_unavailable", error_code(exc), tuple(run.statuses))
    except (DomainError, ValueError, OSError) as exc:  # the search failed, or an answer could not be stored
        return RunReport("error", error_code(exc), tuple(run.statuses))
    finally:
        await run.close_form()
    return RunReport("finished" if run.found else "nothing_left", statuses=tuple(run.statuses))
