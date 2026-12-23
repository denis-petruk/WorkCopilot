"""What an automatic run asks its owner, and what it reports. The terminal and the local page implement this."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from job_automation.entrypoints.config import AppSettings
from job_automation.tailoring.application.service import Decision
from job_automation.tailoring.domain.documents import DocumentPair

HandoffResult = Literal["submitted", "not_submitted", "stop"]
EventKind = Literal["searching", "posting", "documents", "form", "submitted", "skipped", "waiting", "cycle", "finished"]


@dataclass(frozen=True)
class RunEvent:
    """One progress line for the owner. `text` is plain language; it carries no contact details."""

    kind: EventKind
    text: str
    job_key: str = ""
    company: str = ""
    title: str = ""
    url: str = ""
    to_complete: tuple[str, ...] = ()  # form fields the owner fills before clicking Submit


class OwnerPrompts(Protocol):
    """Every method may block for as long as the owner needs. Raise `ReviewCancelled` to cancel."""

    async def review(self, pair: DocumentPair) -> Decision: ...

    async def pause(self, reason: str) -> bool:
        """A CAPTCHA or another check in the open browser window. True when the owner has completed it."""
        ...

    async def ask(self, question: Any) -> str:
        """One question only the owner can answer. Blank leaves it unanswered."""
        ...

    async def handoff(self, job_key: str, submitted: Callable[[], bool]) -> HandoffResult:
        """The form is filled and open. Return when `submitted()` is true or the owner moves on. Never clicks."""
        ...


class RunPrompts(OwnerPrompts, Protocol):
    """What the run graph asks: ``auto`` picks what to reopen itself and passes the rest to the owner."""

    async def select(self, parked: list[Any]) -> dict[str, list[str]]: ...


class AutoRun(Protocol):
    """`run_auto` in `_auto.py`: search, prepare and fill until nothing is left, a limit is reached or `stop` is set."""

    def __call__(
        self, settings: AppSettings, prompts: OwnerPrompts, on_event: Callable[[RunEvent], None],
        stop: threading.Event, *, title: str = "", location: str = "",
    ) -> int: ...
