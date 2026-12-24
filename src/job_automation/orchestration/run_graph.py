"""One round of the search as a graph::

    search -> match (each posting) -> write -> approve* -> fill -> hand_over* -> record -> write (the next best) ...

``*`` is an interrupt: the graph stops there until the owner has answered. A step that cannot be done goes straight
to ``record`` with its reason. Nothing is resumed after a restart: a job in progress starts over, and one that
reached Submit is never offered again.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine, Mapping
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command

from job_automation.forms.application.service import FormUnusable
from job_automation.forms.ports import PageError
from job_automation.orchestration.document_nodes import approve, write
from job_automation.orchestration.form_nodes import fill, hand_over, record
from job_automation.orchestration.posting_nodes import match, search
from job_automation.orchestration.run_context import RunContext, error_code
from job_automation.orchestration.run_edges import RunState
from job_automation.orchestration.run_ports import RunPorts, RunReport
from job_automation.shared.errors import DomainError
from job_automation.shared.llm import LLMUnavailable
from job_automation.shared.llm_trace import run_trace

_START: RunState = {"queue": [], "ranked": [], "recheck": [], "outcome": None}
_MAX_STEPS = 1000  # far above what one page of postings can take


Node = Callable[[RunContext, RunState], Coroutine[Any, Any, Mapping[str, Any]]]
_NODES: tuple[Node, ...] = (search, match, write, approve, fill, hand_over, record)
_ENDS_THE_JOB = {"write": "docs", "fill": "form"}


def _step(run: RunContext, node: Node) -> Any:  # what LangGraph takes as a node
    """A node with its model calls traced under its name. Documents or a form that cannot be done end this job with a
    reason, and the run goes on. An outage of the model service is not the job's fault: it ends the run."""
    async def step(state: RunState) -> Mapping[str, Any]:
        with run_trace(node.__name__, run.ports.run_id):
            try:
                return await node(run, state)
            except (FormUnusable, PageError, DomainError, ValueError, OSError) as exc:
                if node.__name__ not in _ENDS_THE_JOB or isinstance(exc, LLMUnavailable):
                    raise
                return {"outcome": ("skipped", f"{_ENDS_THE_JOB[node.__name__]}:{error_code(exc)}")}

    return step


def _unless_over(step: str) -> Callable[[RunState], str]:
    return lambda state: "record" if state["outcome"] else step


def build_graph(run: RunContext) -> CompiledStateGraph[Any, Any, Any, Any]:
    graph = StateGraph(RunState)
    for node in _NODES:
        graph.add_node(node.__name__, _step(run, node))
    graph.add_edge(START, "search")
    graph.add_edge("hand_over", "record")
    graph.add_conditional_edges("search", lambda state: "match" if state["queue"] else END, ["match", END])
    for before in ("match", "record"):
        graph.add_conditional_edges(before, lambda state: "write" if state["ranked"] else END, ["write", END])
    for before, step in (("write", "approve"), ("approve", "fill"), ("fill", "hand_over")):
        graph.add_conditional_edges(before, _unless_over(step), [step, "record"])
    return graph.compile(checkpointer=InMemorySaver())  # the run lives only as long as this process


async def _ask_owner(run: RunContext, stop: dict[str, Any]) -> bool:
    """Put one of the two stops to the owner and return the answer the graph resumes with."""
    person, job, documents = run.ports.person, run.jobs[stop["job"]], run.documents
    assert documents is not None
    if stop["stop"] == "approve":
        return await person.approve(job, documents, run.sent_to_company(job))
    said_sent = await person.hand_over(job, stop["recheck"], run.submitted, run.submit, run.show)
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
