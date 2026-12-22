"""CLI driver for the run graph: the terminal interrupt handler and the run-scoped browser session (S31-03)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from typing import Any, Literal, TypeVar, cast

from job_automation.forms.ports import PagePort
from job_automation.jobs.application.pipeline import TailoredPosting
from job_automation.jobs.domain.models import Job
from job_automation.jobs.ports import PostingScratch, ReviewCancelled
from job_automation.orchestration.run_edges import InterruptPayload, ResumeValue
from job_automation.shared.ids import stable_id
from job_automation.tailoring.application.service import Decision
from job_automation.tailoring.domain.documents import DocumentPair
from job_automation.tailoring.ports import Kind

_T = TypeVar("_T")


@dataclass
class PairBox:
    """The posting the run is on: its job, its reviewed pair and which document the user asked to change."""

    job: Job | None = None
    pair: DocumentPair | None = None
    revise_kind: Kind = "letter"

    def set_posting(self, job: Job | None, pair: DocumentPair | None) -> None:
        """The `PipelinePorts.on_posting` hook: the graph loaded (or cleared) the posting it is on."""
        self.job, self.pair = job, pair

    def holds(self, session: BrowserRunSession | None, key: str) -> bool:
        """False when the box holds another posting than `key`, or when the session cannot confirm `key`: fail closed.

        A box that holds a posting while the session has no scratch for `key` cannot be confirmed: False. An empty
        box holds nothing to show or fill (the launcher refuses without a job); a handler built without any session
        has no run-scoped identity source and is not checked.
        """
        if session is None:
            return True
        scratch = session.scratch(key)
        if scratch is None:
            return self.job is None
        return self.job is not None and self.job.job_id == stable_id("pipeline-job", scratch.identity)

    def target(self) -> tuple[Kind, tuple[str, ...]]:
        """The document to revise and its flags (the Python feedback comes from these)."""
        if self.pair is None:
            return self.revise_kind, ()
        document = self.pair.resume if self.revise_kind == "resume" else self.pair.letter
        return self.revise_kind, document.flags


def track_pairs(
    tailor: Callable[[Job], Awaitable[Mapping[str, str | bytes] | TailoredPosting]], box: PairBox
) -> Callable[[Job], Awaitable[Mapping[str, str | bytes] | TailoredPosting]]:
    """Wrap the gated tailor so the handler can show the pair the graph holds."""

    async def tracked(job: Job) -> Mapping[str, str | bytes] | TailoredPosting:
        result = await tailor(job)
        box.job = job
        box.pair = result.pair if isinstance(result, TailoredPosting) else None
        return result

    return tracked


def track_revisions(
    revise: Callable[[Job, str], Awaitable[TailoredPosting]], box: PairBox
) -> Callable[[Job, str], Awaitable[TailoredPosting]]:
    async def tracked(job: Job, key: str) -> TailoredPosting:
        result = await revise(job, key)
        box.job, box.pair = job, result.pair
        return result

    return tracked


class TerminalInterruptHandler:
    """Maps interrupt payloads to the unchanged terminal prompts; answers are never part of a resume value (D27)."""

    def __init__(
        self,
        *,
        pause: Callable[[str], Awaitable[bool]],
        final_review: Callable[[tuple[tuple[str, str], ...]], Awaitable[Literal["submit", "changes"]]],
        review: Callable[[DocumentPair], Awaitable[Decision]],
        box: PairBox,
        session: BrowserRunSession | None = None,
        select: Callable[[list[Any]], Awaitable[Any]] | None = None,
        ask: Callable[[Any], Awaitable[str]] | None = None,
        save_answer: Callable[[Any, str], None] | None = None,
        mark_submitted: Callable[[str], None] | None = None,
    ) -> None:
        self._mark_submitted = mark_submitted
        self._pause, self._final, self._review, self._box = pause, final_review, review, box
        self._session = session
        self._select, self._ask, self._save = select, ask, save_answer

    def _confirm_unsent(self, parked: list[Any], select: Callable[[list[Any]], Awaitable[Any]]) -> Any:
        """Before a form handed over and not submitted is reopened, ask again: the click may have happened."""
        decision = asyncio.run(_wait(select(list(parked))))
        if self._ask is None or self._mark_submitted is None or not isinstance(decision, dict):
            return decision
        finish = list(decision.get("finish", []))
        for entry in parked:
            key = entry["job_key"]
            if key not in finish or "NOT_SUBMITTED" not in entry["reasons"]:
                continue
            label = f"Did you already submit your application to {entry['employer']}?"
            question = {"id": f"submitted|{key}", "scope": "profile", "label": label, "choices": ["yes", "no"]}
            answer = asyncio.run(_wait(self._ask(question))).strip().casefold()
            if answer not in ("n", "no"):
                finish.remove(key)  # "yes" is recorded; no clear answer leaves it as it is
            if answer in ("y", "yes"):
                self._mark_submitted(key)
        return {**decision, "finish": finish}

    def __call__(self, payload: InterruptPayload) -> ResumeValue:
        """Runs in the graph's thread (R1): each prompt is its own `asyncio.run`; Ctrl-C propagates (paused)."""
        kind = payload.get("kind")
        data: Any = payload
        if kind in ("doc_review", "final_review") and not self._box.holds(self._session, data["job_key"]):
            return "cancel"  # the box holds another posting's documents: never review or fill them
        try:
            if kind == "captcha":
                return "done" if asyncio.run(_wait(self._pause("CAPTCHA"))) else "timeout"
            if payload["kind"] == "final_review":
                live = self._session.field_rows(payload["job_key"]) if self._session is not None else ()
                return asyncio.run(
                    _wait(self._final((*live, *_rows(payload["pages"], payload["unresolved_labels"]))))
                )
            if kind == "doc_review" and self._box.pair is not None:
                decision = asyncio.run(_wait(self._review(self._box.pair)))
                if decision.action in ("approve", "skip"):
                    return cast(ResumeValue, decision.action)
                self._box.revise_kind = decision.kind
                return "revise"
            if kind == "resolve_select" and self._select is not None:
                return cast(ResumeValue, self._confirm_unsent(data["parked"], self._select))
            if kind == "resolve_ask" and self._ask is not None and self._save is not None:
                answered: list[str] = []
                for question in data["questions"]:
                    answer = asyncio.run(_wait(self._ask(question))).strip()
                    if answer:
                        self._save(question, answer)  # saved by the driver; only the id is resumed (D27)
                        answered.append(question["id"])
                return {"answered": answered}
        except (EOFError, ReviewCancelled):  # the real prompts turn EOF into ReviewCancelled
            return "cancel" if kind in ("resolve_select", "resolve_ask") else "eof"
        return "cancel"  # unknown or unanswerable: fail closed, never submit


async def _wait(awaitable: Awaitable[_T]) -> _T:
    return await awaitable


def _rows(pages: int, labels: list[str]) -> tuple[tuple[str, str], ...]:
    return (("Pages filled", str(pages)), *(("Unresolved", label) for label in labels))


Launcher = Callable[[str, str], AbstractAsyncContextManager[PagePort]]


@dataclass
class BrowserRunSession:
    """RunSession over the browser launcher: one page per posting, kept until `close` (D8)."""

    launcher: Launcher
    loop: asyncio.AbstractEventLoop | None = None
    _pages: dict[str, PagePort] = field(default_factory=dict)
    _contexts: list[AbstractAsyncContextManager[PagePort]] = field(default_factory=list)
    _scratch: dict[str, PostingScratch] = field(default_factory=dict)

    def page(self, job_key: str) -> PagePort | None:
        return self._pages.get(job_key)

    def current(self) -> tuple[str, PagePort] | None:
        """The posting whose window is open now (one at a time)."""
        return next(iter(self._pages.items()), None)

    def open_page(self, job_key: str, url: str) -> PagePort:
        """Called from the graph's thread: the browser lives on the run's event loop, where steps use it."""
        if job_key in self._pages:
            return self._pages[job_key]
        if self.loop is None:
            raise RuntimeError("run:session_without_loop")
        return asyncio.run_coroutine_threadsafe(self._open(job_key, url), self.loop).result()

    async def _open(self, job_key: str, url: str) -> PagePort:
        # The persistent browser profile holds one Chrome at a time: close the previous posting's window first.
        await self._close_contexts()
        context = self.launcher(job_key, url)
        page = await context.__aenter__()
        self._contexts.append(context)
        self._pages[job_key] = page
        return page

    def field_rows(self, job_key: str) -> tuple[tuple[str, str], ...]:
        """Label/value of every non-file field on the live page (as `apply` shows); called from the graph's thread."""
        page = self._pages.get(job_key)
        if page is None or self.loop is None:
            return ()
        snapshot = asyncio.run_coroutine_threadsafe(page.snapshot(), self.loop).result()
        return tuple((f.label, f.value) for f in snapshot.fields if f.kind != "file")

    def scratch(self, job_key: str) -> PostingScratch | None:
        return self._scratch.get(job_key)

    def keep(self, job_key: str, scratch: PostingScratch) -> None:
        self._scratch[job_key] = scratch

    async def _close_contexts(self) -> None:
        contexts, self._contexts = self._contexts[::-1], []
        self._pages.clear()
        for context in contexts:
            await context.__aexit__(None, None, None)

    async def aclose(self) -> None:
        self._scratch.clear()
        await self._close_contexts()

    def close(self) -> None:
        """Sync close for the port; the entrypoint awaits `aclose` on the run's loop."""
        loop = self.loop
        if loop is None or not loop.is_running():
            self._pages.clear()
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            loop.create_task(self.aclose())
        else:
            asyncio.run_coroutine_threadsafe(self.aclose(), loop).result()


__all__ = ["BrowserRunSession", "PairBox", "TerminalInterruptHandler", "track_pairs", "track_revisions"]
