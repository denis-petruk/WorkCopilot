"""The automatic run behind the local page: what it asks the owner, and what it reported so far."""

from __future__ import annotations

import asyncio
import importlib
import itertools
import threading
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Any, cast

from job_automation.entrypoints import _job_search
from job_automation.entrypoints._prompts import AutoRun, HandoffResult, RunEvent
from job_automation.entrypoints.config import AppSettings
from job_automation.forms.domain.fill import is_one_time, question_text
from job_automation.infrastructure.documents.pdf_writer import render_letter_pdf, render_resume_pdf
from job_automation.jobs.ports import ReviewCancelled
from job_automation.tailoring.application.service import Decision
from job_automation.tailoring.domain.documents import DocumentPair, hard_flags, preview_lines

_POLL_S = 0.2
_KEPT_EVENTS = 200
_REASONS = {
    "config:nvidia_api_key_required": "There’s no NVIDIA key yet. Add it first.",
    "run:no_candidate": "There’s no résumé yet. Add yours first.",
    "run:unconfirmed_candidate": "Check your details under your résumé first.",
    "candidate:resume_review_required": "Upload your résumé once more, so you can check what gets sent.",
    "candidate:resume_upload_required": "Your saved profile is from an older version. Upload your résumé again.",
    "candidate:role_review_required": "Some jobs on your résumé need a quick look from you.",
    "run:already_active": "WorkCopilot is already running somewhere else. Close that one and try again.",
}


class NotAllowed(Exception):
    """A request that cannot be done now. The message is plain text for the owner."""


def plain_error(exc: Exception) -> str:
    """A short explanation. Only a typed code or the error's type name is shown, never its free text."""
    message = str(exc)
    if message in _REASONS:
        return _REASONS[message]
    code = message if 0 < len(message) < 80 and " " not in message and ":" in message else type(exc).__name__
    return f"Something went wrong ({code})."


def _answer_note(label: str, scope: str) -> str:
    """What happens to the answer, so the page never says it is saved when it is not."""
    if is_one_time(label):
        return "Just for this application. It isn’t saved, so you’ll be asked again next time."
    if scope == "profile":
        return "It’s kept with your details."
    if scope == "any employer":
        return "It’s used whenever an employer asks this. You can change it in your saved answers."
    return f"It’s only used for {scope}. You can change it in your saved answers."


def default_auto_run() -> AutoRun:
    return cast(AutoRun, importlib.import_module("job_automation.entrypoints._auto").run_auto)


@dataclass
class _Pending:
    id: str
    data: dict[str, Any]
    parse: Callable[[dict[str, Any]], Any]
    files: dict[str, bytes] = field(default_factory=dict)
    answered: bool = False
    result: Any = None


class WebPrompts:
    """`OwnerPrompts` for the page. One decision is open at a time; Stop cancels whatever is waiting."""

    def __init__(self, stop: threading.Event) -> None:
        self.stop = stop
        self.posting: tuple[str, str] = ("", "")  # company and title of the posting the run is on
        self.to_complete: tuple[str, ...] = ()  # fields of the open form the owner still has to fill
        self._lock = threading.Lock()
        self._pending: _Pending | None = None
        self._ids = itertools.count(1)

    def decision(self) -> dict[str, Any] | None:
        pending = self._pending
        return None if pending is None or pending.answered else {"id": pending.id, **pending.data}

    def file(self, decision_id: str, name: str) -> bytes | None:
        pending = self._pending
        return pending.files.get(name) if pending is not None and pending.id == decision_id else None

    def answer(self, decision_id: str, payload: dict[str, Any]) -> None:
        with self._lock:
            pending = self._pending
            if pending is None or pending.answered or pending.id != decision_id:
                raise NotAllowed("That question is already closed.")
            try:
                pending.result = pending.parse(payload)
            except (KeyError, TypeError, ValueError):
                raise NotAllowed("That answer didn’t come through. Try again.") from None
            pending.answered = True

    async def _wait(
        self,
        data: dict[str, Any],
        parse: Callable[[dict[str, Any]], Any],
        cancelled: Callable[[], Any],
        *,
        poll: Callable[[], Any] | None = None,
        files: dict[str, bytes] | None = None,
    ) -> Any:
        pending = _Pending(f"d{next(self._ids)}", data, parse, files or {})
        while True:
            if self.stop.is_set():
                return cancelled()
            with self._lock:
                if self._pending is None:
                    self._pending = pending
                    break
            await asyncio.sleep(_POLL_S)
        try:
            while not pending.answered:
                if self.stop.is_set():
                    return cancelled()
                if poll is not None and (found := poll()) is not None:
                    return found
                await asyncio.sleep(_POLL_S)
            return pending.result
        finally:
            with self._lock:
                self._pending = None

    async def review(self, pair: DocumentPair) -> Decision:
        company, title = self.posting
        files: dict[str, bytes] = {}
        try:
            files["resume.pdf"] = render_resume_pdf(pair.resume.text)
            files["letter.pdf"] = render_letter_pdf(
                pair.letter.text, pair.resume.text, company=company, role=title, today=date.today()
            )
        except ValueError:
            pass  # the page shows the text, which is what would be rendered
        flags = [
            {
                "document": "Résumé" if document is pair.resume else "Cover letter",
                "text": _job_search.flag_text(code),
                "serious": bool(hard_flags((code,))),
            }
            for document in (pair.resume, pair.letter)
            for code in document.flags
        ]

        def parse(payload: dict[str, Any]) -> Decision:
            if payload["action"] in ("approve", "skip"):
                return Decision(payload["action"])
            kind = payload["kind"]
            if payload["action"] != "revise" or kind not in ("resume", "letter"):
                raise ValueError("review")
            return Decision("revise", kind)

        def cancelled() -> Decision:
            raise ReviewCancelled

        data = {
            "kind": "review", "company": company, "title": title, "flags": flags, "files": sorted(files),
            "resume": preview_lines(pair.resume.text), "letter": preview_lines(pair.letter.text),
        }
        return cast(Decision, await self._wait(data, parse, cancelled, files=files))

    async def pause(self, reason: str) -> bool:
        def parse(payload: dict[str, Any]) -> bool:
            return payload["done"] is True

        return bool(await self._wait({"kind": "pause", "reason": reason}, parse, lambda: False))

    async def select(self, parked: list[Any]) -> dict[str, list[str]]:
        items = [
            {
                "job_key": e["job_key"], "employer": e["employer"],
                "reasons": list(e["reasons"]), "resumable": bool(e["resumable"]),
            }
            for e in parked
        ]

        def parse(payload: dict[str, Any]) -> dict[str, list[str]]:
            finish, close = set(payload["finish"]), set(payload["close"])
            return {
                "finish": [e["job_key"] for e in items if e["job_key"] in finish and e["resumable"]],
                "close": [e["job_key"] for e in items if e["job_key"] in close - finish],
            }

        shown = [{**e, "reasons": [_job_search.plain_reason(r) for r in e["reasons"]]} for e in items]
        data = {"kind": "select", "parked": shown}
        return cast(
            "dict[str, list[str]]", await self._wait(data, parse, lambda: {"finish": [], "close": []})
        )

    async def ask(self, question: Any) -> str:
        label, scope = str(question["label"]), str(question.get("scope", ""))
        data = {
            "kind": "ask", "label": question_text(label), "note": _answer_note(label, scope),
            "choices": list(question.get("choices") or ()),
        }

        def parse(payload: dict[str, Any]) -> str:
            return str(payload["answer"]).strip()[:4000]

        return str(await self._wait(data, parse, lambda: ""))

    async def handoff(self, job_key: str, submitted: Callable[[], bool]) -> HandoffResult:
        company, title = self.posting

        def parse(payload: dict[str, Any]) -> HandoffResult:
            if payload["result"] not in ("submitted", "not_submitted"):
                raise ValueError("handoff")
            return cast(HandoffResult, payload["result"])

        data = {"kind": "handoff", "company": company, "title": title, "complete": list(self.to_complete)}
        return cast(
            HandoffResult,
            await self._wait(data, parse, lambda: "stop", poll=lambda: "submitted" if submitted() else None),
        )


class RunController:
    """One run at a time, on its own thread. `auto_run` returns the `AutoRun` to call."""

    def __init__(self, auto_run: Callable[[], AutoRun] = default_auto_run) -> None:
        self._auto_run = auto_run
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self.stop_event = threading.Event()
        self.prompts = WebPrompts(self.stop_event)
        self._events: list[dict[str, Any]] = []
        self._counts: Counter[str] = Counter()
        self._postings: set[str] = set()
        self._status, self._message = "idle", ""

    @property
    def active(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, title: str, location: str) -> None:
        with self._lock:
            if self.active:
                raise NotAllowed("It’s already looking.")
            try:
                run = self._auto_run()
            except (ImportError, AttributeError):
                raise NotAllowed("This version does not include the automatic search yet.") from None
            self.stop_event = threading.Event()
            self.prompts = WebPrompts(self.stop_event)
            self._events, self._counts, self._postings = [], Counter(), set()
            self._status, self._message = "running", ""
            self._thread = threading.Thread(target=self._drive, args=(run, title, location), daemon=True)
            self._thread.start()

    def _drive(self, run: AutoRun, title: str, location: str) -> None:
        try:
            settings = AppSettings()  # read now, so the key saved on the page is in it
            code = run(settings, self.prompts, self.on_event, self.stop_event, title=title, location=location)
        except ReviewCancelled:
            code = 0
        except Exception as exc:  # the thread must report, not die silently
            self._status, self._message = "failed", plain_error(exc)
            return
        if self.stop_event.is_set():
            self._status, self._message = "finished", "Stopped. Pick it up again whenever you like."
        elif code:
            self._status, self._message = "failed", "It stopped early. Here’s how far it got."
        else:
            self._status, self._message = "finished", "That’s everything for now."

    def on_event(self, event: RunEvent) -> None:
        with self._lock:
            if event.company or event.title:
                self.prompts.posting = (event.company, event.title)
            if event.kind == "form" or event.to_complete:  # a new form starts with nothing left over
                self.prompts.to_complete = event.to_complete
            if event.job_key:
                self._postings.add(event.job_key)
            self._counts[event.kind] += 1
            self._events = [*self._events[-_KEPT_EVENTS + 1 :], asdict(event)]

    def stop(self) -> None:
        self.stop_event.set()

    def join(self, timeout: float) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def state(self) -> dict[str, Any]:
        with self._lock:
            status = "stopping" if self.active and self.stop_event.is_set() else self._status
            current = next((e for e in reversed(self._events) if e["title"] or e["company"]), None)
            return {
                "status": status,
                "message": self._message,
                "current": current if self.active else None,
                "counts": {
                    "postings": len(self._postings),
                    "submitted": self._counts["submitted"],
                    "skipped": self._counts["skipped"],
                },
                "events": list(self._events),
            }
