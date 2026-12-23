"""What a run needs from the outside, and what it reports back."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from job_automation.forms.ports import PagePort
from job_automation.jobs.application.pipeline import PrescreenProfile
from job_automation.jobs.domain.models import DomainModel, Job, JobChunks, ProviderPosting, SkipReason
from job_automation.jobs.domain.policies import AuthorizationFact, CandidateBackground, PostingPrint, Qualification
from job_automation.jobs.ports import JobModelCache, JobModelExtractor, SearchStats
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
class CandidateFacts:
    """What matching needs from the confirmed profile, read once per run."""

    skills: PrescreenProfile
    evidence: tuple[Callable[[Qualification], bool], Sequence[AuthorizationFact]]
    background: CandidateBackground
    countries: frozenset[str]  # where the owner has answered the two legal questions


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
        self, job: Job, still_empty: Sequence[str], submitted: Callable[[], Awaitable[bool]]
    ) -> bool:
        """Wait until the owner has pressed Submit in Chrome (``submitted`` reads the page) or says they did not."""
        ...


class OutcomeStore(Protocol):
    """Append-only posting outcomes."""

    def latest(self) -> Mapping[str, SeenRecord]: ...
    def prints(self) -> Mapping[str, tuple[PostingPrint, str]]: ...
    def record(self, run_id: str, key: str, row: OutcomeRecord) -> None: ...


class PostingOutcome(DomainModel):
    key: str
    last_step: Step
    status: OutcomeStatus
    reason: str = ""
    detail: str = ""
    coverage: float | None = None
    matched: int = 0  # counts of requirement groups, never their labels
    missing: int = 0
    flags: tuple[str, ...] = ()
    documents: tuple[str, ...] = ()  # file names written for this posting
    form_site: str = ""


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
    describe: Callable[[ProviderPosting], Awaitable[str | SkipReason]]
    applied: Callable[[ProviderPosting], bool]  # recorded as sent in the job table of an older version
    outcomes: OutcomeStore
    older_print: Callable[[str], PostingPrint | None]  # a posting recorded before the store kept prints
    versions: Callable[[], VersionStamp]
    facts: Callable[[], CandidateFacts]
    chunk: Callable[[str], JobChunks]
    extractor: JobModelExtractor
    cache: JobModelCache
    cache_key: Callable[[JobChunks], str]
    cache_version: str
    writer: Writer
    open_form: Callable[[str], AbstractAsyncContextManager[PagePort]]
    fill_form: Callable[[PagePort, Job, DocumentPair, str, str], Awaitable[tuple[str, ...]]]  # résumé, letter paths
    save: Callable[[str, str, object], Path]  # posting key or "", file name, JSON data, text or bytes
    person: Person
    say: Callable[[RunEvent], None]
    room: Callable[[], int]  # applications left under today's limit
    finish: Callable[[RunReport], None]  # keeps the report, also of a run that was stopped
    trace: Callable[[dict[str, object]], None]  # one row per step: ids, codes and seconds, never text
    # (exception, step, posting key, company, title); company and title only scrub labels
    on_failure: Callable[[BaseException, str, str, str, str], None]
