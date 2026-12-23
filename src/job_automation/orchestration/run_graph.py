"""One round of the search as a graph::

    search -> match (each posting) -> write -> approve* -> fill -> hand_over* -> record -> write (the next best) ...

``*`` is an interrupt: the graph stops there until the owner has answered. A step that cannot be done goes straight
to ``record`` with its reason. Nothing is resumed after a restart: a job in progress starts over, and one that
reached Submit is never offered again.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping
from typing import Any, Protocol

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.errors import GraphInterrupt
from langgraph.graph import START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command

from job_automation.orchestration.document_nodes import DocumentNodes
from job_automation.orchestration.form_nodes import FormNodes
from job_automation.orchestration.posting_nodes import PostingNodes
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

_START: RunState = {"queue": [], "ranked": [], "answer": None, "rewrites": 0, "still_empty": [], "outcome": None}
_MAX_STEPS = 1000  # far above what one page of postings can take


class Node(Protocol):
    async def __call__(self, state: RunState) -> Mapping[str, Any]: ...


def _traced(run: RunContext, name: str, node: Node) -> Node:
    """Leave one trace line per step: which posting, how long and how it ended, in codes only."""
    async def step(state: RunState) -> Mapping[str, Any]:
        posting = next(iter(state["ranked"]), "")  # empty while many are matched
        started, reported, ended = time.perf_counter(), len(run.outcomes), "ok"
        try:
            with run_trace(name, run.ports.run_id):
                result = await node(state)
            if outcome := result.get("outcome"):
                ended = ":".join(outcome)
            elif name == "record" and len(run.outcomes) > reported:
                ended = f"{run.outcomes[-1].status}:{run.outcomes[-1].reason}"
            return result
        except GraphInterrupt:
            ended = "waiting_for_owner"
            raise
        except BaseException as exc:
            ended = type(exc).__name__
            raise
        finally:
            seconds = round(time.perf_counter() - started, 1)
            run.ports.trace({"event": "step", "node": name, "run_id": run.ports.run_id, "posting": posting,
                             "seconds": seconds, "outcome": ended})

    return step


def build_graph(run: RunContext) -> CompiledStateGraph[Any, Any, Any, Any]:
    postings, documents, form = PostingNodes(run), DocumentNodes(run), FormNodes(run)
    graph = StateGraph(RunState)
    graph.add_node("search", _traced(run, "search", postings.search))
    graph.add_node("match", _traced(run, "match", postings.match))
    graph.add_node("write", _traced(run, "write", documents.write))
    graph.add_node("approve", _traced(run, "approve", documents.approve))
    graph.add_node("fill", _traced(run, "fill", form.fill))
    graph.add_node("hand_over", _traced(run, "hand_over", form.hand_over))
    graph.add_node("record", _traced(run, "record", form.record))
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
    said_sent = await person.hand_over(job, stop["still_empty"], run.submitted)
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
    run = RunContext(ports, ports.facts())

    def report(stopped: Any, error: str = "") -> RunReport:
        made = RunReport(
            run_id=ports.run_id, stopped=stopped, error=error, postings=tuple(run.outcomes),
            search=ports.search_stats(),
        )  # fmt: skip
        ports.finish(made)
        return made

    try:
        await _drive(run)
    except asyncio.CancelledError:
        if (item := run.handed_over) is not None:
            if await run.submitted():
                run.persist(item, "applied", "OWNER_SUBMITTED")
                run.say("submitted", "You sent it.", item)
            else:
                run.say("waiting", "Stopped before it was clear if you sent this one. It won’t come up again.", item)
        report("stopped")
        raise
    except LLMUnavailable as exc:
        run.failed(exc, "")
        return report("model_unavailable", error_code(exc))
    except (DomainError, ValueError, OSError) as exc:  # the search failed, or an answer could not be stored
        run.failed(exc, "")
        return report("error", error_code(exc))
    except Exception as exc:
        run.failed(exc, "")
        raise
    finally:
        await run.close_form()
    return report("finished" if run.found else "nothing_left")
