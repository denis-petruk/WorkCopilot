"""What a run needs from the outside, and what it reports back."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from job_automation.forms.ports import PagePort
from job_automation.jobs.application.pipeline import CandidateFacts
from job_automation.jobs.domain.models import DomainModel, Job, JobModel, ProviderPosting
from job_automation.jobs.domain.policies import PostingPrint
from job_automation.jobs.ports import SearchStats
from job_automation.orchestration.run_edges import OutcomeRecord, OutcomeStatus, SeenRecord, VersionStamp
from job_automation.tailoring.domain.documents import DocumentPair
from job_automation.tailoring.ports import Kind

Step = Literal["search", "match", "write", "approve", "fill", "hand_over", "record"]
Answer = Literal["approve", "skip", "rewrite_resume", "rewrite_letter"]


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


class Writer(Protocol):
    """Runs on a worker thread, because the model calls inside block."""

    def write(self, job: Job) -> Coroutine[None, None, Documents]: ...
    def rewrite(self, job: Job, pair: DocumentPair, kind: Kind) -> Coroutine[None, None, Documents]: ...


class Person(Protocol):
    """The two stops of an application. Nothing else in a run waits for the owner."""

    async def approve(self, job: Job, documents: Documents, *, rewrites_left: int) -> Answer: ...

    async def hand_over(
        self, job: Job, recheck: Sequence[str], submitted: Callable[[], Awaitable[bool]]
    ) -> bool:
        """Wait until the owner has pressed Submit in Chrome (``submitted`` reads the page) or says they did not."""
        ...


class OutcomeStore(Protocol):
    """Append-only posting outcomes."""

    def latest(self) -> Mapping[str, SeenRecord]: ...
    def prints(self) -> Mapping[str, PostingPrint]: ...
    def record(self, run_id: str, key: str, row: OutcomeRecord) -> None: ...


class PostingOutcome(DomainModel):
    key: str
    last_step: Step
    status: OutcomeStatus
    reason: str = ""
    flags: tuple[str, ...] = ()
    documents: tuple[str, ...] = ()  # file names written for this posting


class RunReport(DomainModel):
    run_id: str
    stopped: Literal["finished", "nothing_left", "stopped", "model_unavailable", "error"]
    error: str = ""
    postings: tuple[PostingOutcome, ...] = ()
    search: SearchStats = SearchStats()

    def count(self, status: OutcomeStatus) -> int:
        return sum(posting.status == status for posting in self.postings)


@dataclass(frozen=True, slots=True, kw_only=True)
class RunPorts:
    run_id: str
    search: Callable[[], Awaitable[Sequence[ProviderPosting]]]
    search_stats: Callable[[], SearchStats]
    describe: Callable[[ProviderPosting], Awaitable[str]]  # a ValueError names why there is no text
    outcomes: OutcomeStore
    versions: VersionStamp
    facts: CandidateFacts
    read: Callable[[ProviderPosting, str], Coroutine[None, None, JobModel]]  # with its text
    writer: Writer
    open_form: Callable[[str], AbstractAsyncContextManager[PagePort]]
    fill_form: Callable[[PagePort, Job, DocumentPair, str, str], Awaitable[tuple[str, ...]]]  # résumé, letter paths
    save: Callable[[str, str, object], Path]  # posting key or "", file name, JSON data, text or bytes
    person: Person
    say: Callable[[RunEvent], None]
    room: Callable[[], int]  # applications left under today's limit
    finish: Callable[[RunReport], object]  # keeps the report, also of a run that was stopped
    trace: Callable[[dict[str, object]], None]  # one row per step: ids, codes and seconds, never text
