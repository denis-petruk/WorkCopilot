"""The search behind the page: its two stops, what it reported so far, and Stop."""

from __future__ import annotations

import asyncio
import itertools
import threading
from collections import Counter
from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any, Final, cast, get_args

from job_automation.entrypoints._owner import NotAllowed, plain_error
from job_automation.entrypoints._search import Ending
from job_automation.jobs.domain.models import Job
from job_automation.orchestration.run_ports import Answer, Documents, RunEvent
from job_automation.tailoring.domain.documents import preview_lines

_POLL_S: Final = 0.2
_KEPT_EVENTS: Final = 1000
_NOTES: Final = {
    "bullet_dropped": "Something about your work was left out because it couldn’t be checked.",
    "own_words": "One job uses your own lines, because the rewritten ones didn’t match your résumé.",
}


@dataclass
class _Stop:
    """One open decision. ``allowed`` holds the only answers it takes."""

    id: str
    data: dict[str, Any]
    allowed: tuple[str, ...]
    files: Mapping[str, str | bytes]
    answer: str | None = None


class WebPerson:
    """The two stops of an application, on the page. Answers arrive from the page's request threads."""

    def __init__(self) -> None:
        self._open: _Stop | None = None
        self._ids = itertools.count(1)
        self._lock = threading.Lock()

    def decision(self) -> dict[str, Any] | None:
        stop = self._open
        return None if stop is None or stop.answer is not None else {"id": stop.id, **stop.data}

    def file(self, stop_id: str, name: str) -> bytes | None:
        stop = self._open
        data = stop.files.get(name) if stop is not None and stop.id == stop_id and name.endswith(".pdf") else None
        return data if isinstance(data, bytes) else None

    def answer(self, stop_id: str, answer: str) -> None:
        with self._lock:
            stop = self._open
            if stop is None or stop.answer is not None or stop.id != stop_id:
                raise NotAllowed("That question is already closed.")
            if answer not in stop.allowed:
                raise NotAllowed("That answer didn’t come through. Try again.")
            stop.answer = answer

    async def _wait(
        self, job: Job, data: dict[str, Any], allowed: tuple[str, ...], files: Mapping[str, str | bytes],
        seen: Callable[[], Awaitable[bool]] | None = None,
    ) -> str:
        """The owner's answer, or ``submitted`` as soon as ``seen`` says so. Stop cancels the wait."""
        data |= {"company": job.posting.company, "title": job.posting.title}
        stop = _Stop(f"d{next(self._ids)}", data, allowed, files)
        self._open = stop
        look: asyncio.Task[bool] | None = None
        try:
            while stop.answer is None:
                if seen is not None and look is None:
                    look = asyncio.ensure_future(seen())  # beside the wait: one look at a real page takes seconds
                await asyncio.sleep(_POLL_S)
                if look is not None and look.done():
                    if look.result():
                        return "submitted"
                    look = None
            return stop.answer
        finally:
            self._open = None
            if look is not None and not look.done():
                look.cancel()
                await asyncio.gather(look, return_exceptions=True)

    async def approve(self, job: Job, documents: Documents, *, rewrites_left: int) -> Answer:
        pair = documents.pair
        # a document that fails a serious check never gets here: its job was skipped
        notes = [note for flag, note in _NOTES.items() if flag in pair.resume.flags]
        data = {
            "kind": "review", "notes": notes, "rewrites_left": rewrites_left, "files": sorted(documents.files),
            "resume": preview_lines(pair.resume.text), "letter": preview_lines(pair.letter.text),
        }
        return cast(Answer, await self._wait(job, data, get_args(Answer), documents.files))

    async def hand_over(
        self, job: Job, still_empty: Sequence[str], submitted: Callable[[], Awaitable[bool]]
    ) -> bool:
        data = {"kind": "handoff", "still_empty": list(still_empty)}
        return await self._wait(job, data, ("submitted", "not_submitted"), {}, submitted) == "submitted"


Work = Callable[[WebPerson, Callable[[RunEvent], None]], Coroutine[Any, Any, Ending]]


class RunController:
    """One search at a time, on its own thread. The status changes the moment the work ends, however it ends."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task[Ending] | None = None
        self._thread: threading.Thread | None = None
        self.person = WebPerson()
        self._events: list[RunEvent] = []
        self._status, self._message = "idle", ""

    @property
    def active(self) -> bool:
        return self._status in ("running", "stopping")

    def start(self, work: Work) -> None:
        with self._lock:
            if self.active:
                raise NotAllowed("It’s already looking.")
            self.person, self._events, self._task = WebPerson(), [], None
            self._status, self._message = "running", ""
            self._thread = threading.Thread(target=lambda: asyncio.run(self._drive(work)), daemon=True)
            self._thread.start()

    async def _drive(self, work: Work) -> None:
        with self._lock:
            self._loop = asyncio.get_running_loop()
            self._task = asyncio.create_task(work(self.person, self.on_event))
            if self._status == "stopping":  # Stop was pressed before there was anything to cancel
                self._task.cancel()
        try:
            ending = await self._task
            status, message = "finished" if ending.ok else "failed", ending.text
        except asyncio.CancelledError:
            status, message = "finished", "Stopped. Pick it up again whenever you like."
        except Exception as exc:  # the page must say so: a thread that dies says nothing
            status, message = "failed", plain_error(exc)
        with self._lock:
            self._status, self._message, self._task = status, message, None

    def on_event(self, event: RunEvent) -> None:
        with self._lock:
            self._events = [*self._events[-_KEPT_EVENTS + 1 :], event]

    def stop(self) -> None:
        """Ends the work at the next await, which every wait in a run is. Pressing it twice changes nothing."""
        with self._lock:
            if self._status != "running":
                return
            self._status = "stopping"
            if self._task is not None and self._loop is not None:
                self._loop.call_soon_threadsafe(self._task.cancel)

    def join(self, timeout: float) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def state(self) -> dict[str, Any]:
        with self._lock:
            events, status, message = list(self._events), self._status, self._message
        kinds = Counter(event.kind for event in events)
        current = next((asdict(event) for event in reversed(events) if event.job_key), None)
        return {
            "status": status,
            "message": message,
            "current": current if status == "running" else None,
            "counts": {
                "postings": len({event.job_key for event in events if event.job_key}),
                "submitted": kinds["submitted"], "skipped": kinds["skipped"],
            },
            "events": [asdict(event) for event in events],
        }  # fmt: skip
