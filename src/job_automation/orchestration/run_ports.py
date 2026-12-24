"""What a run needs from the outside, and what it reports back."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from job_automation.forms.ports import PagePort
from job_automation.infrastructure.storage.outcome_repo import SQLiteOutcomeStore
from job_automation.jobs.application.pipeline import CandidateFacts
from job_automation.jobs.domain.models import Job, JobModel, ProviderPosting
from job_automation.orchestration.run_edges import OutcomeStatus, VersionStamp
from job_automation.tailoring.domain.documents import DocumentPair


@dataclass(frozen=True, slots=True)
class RunEvent:
    """One line of progress for the page. Shown as text, never interpreted."""

    kind: Literal["searching", "posting", "documents", "form", "waiting", "submitted", "skipped", "note"]
    text: str
    job_key: str = ""
    company: str = ""
    title: str = ""
    url: str = ""


@dataclass(frozen=True, slots=True)
class Documents:
    """The résumé and letter of one job, and the files that would be uploaded."""

    pair: DocumentPair
    files: Mapping[str, str | bytes]
    refused: tuple[str, ...] = ()  # checks they did not pass: not shown, not sent


class Person(Protocol):
    """The two stops of an application. Nothing else in a run waits for the owner."""

    async def approve(self, job: Job, documents: Documents, sent_here: int) -> bool:
        """Show the documents, and how many applications this company already got."""
        ...

    async def hand_over(
        self, job: Job, recheck: Sequence[str], submitted: Callable[[], Awaitable[bool]],
        submit: Callable[[], Awaitable[bool]], show: Callable[[], Awaitable[Sequence[str]]],
    ) -> bool:
        """Wait until the owner has pressed Submit in Chrome (``submitted`` reads the page) or says they did not.

        ``submit`` presses it for them. It is called only when they turned auto submit on.
        ``show`` opens the filled form in a window for them, and returns what to check in it.
        """
        ...


@dataclass(frozen=True, slots=True)
class RunReport:
    stopped: Literal["finished", "nothing_left", "model_unavailable", "error"]
    error: str = ""
    statuses: tuple[OutcomeStatus, ...] = ()  # how each posting ended


@dataclass(frozen=True, slots=True, kw_only=True)
class RunPorts:
    """Writing runs on a worker thread, because the model calls inside block."""

    run_id: str
    search: Callable[[], Awaitable[Sequence[ProviderPosting]]]
    describe: Callable[[ProviderPosting], Awaitable[str]]  # a ValueError names why there is no text
    outcomes: SQLiteOutcomeStore
    versions: VersionStamp
    facts: CandidateFacts
    read: Callable[[ProviderPosting, str], Coroutine[None, None, JobModel]]  # with its text
    write: Callable[[Job], Coroutine[None, None, Documents]]
    open_form: Callable[[str, bool], AbstractAsyncContextManager[PagePort]]  # with a window or without
    fill_form: Callable[[PagePort, Job, DocumentPair, str, str], Awaitable[tuple[str, ...]]]  # résumé, letter paths
    save: Callable[[str, str, str | bytes], Path]  # posting key, file name, content
    person: Person
    say: Callable[[RunEvent], None]
    room: Callable[[], int]  # applications left under today's limit
