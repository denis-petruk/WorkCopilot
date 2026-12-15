"""Fakes for the compiled run graph tests: the shared pipeline fakes, an OSError extractor and P2 interrupt rigs."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, cast

from job_automation.benchmarks.forms import make_pair
from job_automation.forms.application.account import AccountService
from job_automation.forms.application.service import FillStep, FormCursor, SubmitStep
from job_automation.forms.domain.page import PageSnapshot
from job_automation.forms.ports import PageError, PagePort
from job_automation.jobs.application.pipeline import FormOutcome, PipelinePorts, TailoredPosting
from job_automation.jobs.domain.models import Job, JobModel
from job_automation.jobs.ports import JobChunks, PostingScratch
from job_automation.orchestration.run_edges import OutcomeRecord, ParkedRecord, SeenRecord, VersionStamp
from job_automation.tailoring.domain.documents import Document, DocumentPair
from tests.support.pipeline_fakes import _Fakes, posting

__all__ = [
    "VERSIONS",
    "FakeOutcomes",
    "FakePage",
    "FakeResolver",
    "FakeSession",
    "FakeSubmitLedger",
    "OSErrorExtractor",
    "PageErrorForm",
    "ScriptedHandler",
    "ScriptedSteps",
    "failing_ports",
    "graph_fakes",
    "interactive_ports",
    "stored_reader",
    "synthetic_pair",
]


VERSIONS = VersionStamp("extractor-1", "matcher-1", "catalog-1", "profile-1")


class FakeOutcomes:
    """An in-memory OutcomeStore: latest row wins, `applied` is sticky, `failed` rows count as retries."""

    def __init__(
        self, seen: Mapping[str, SeenRecord] | None = None, *, applied_after: int | None = None, applied_key: str = ""
    ) -> None:
        self.seen: dict[str, SeenRecord] = dict(seen or {})
        self.rows: list[tuple[str, str, OutcomeRecord]] = []
        self.latest_calls = 0
        self.applied_after = applied_after  # after this many latest() calls, `applied_key` reads `applied`
        self.applied_key = applied_key

    def latest(self) -> Mapping[str, SeenRecord]:
        self.latest_calls += 1
        if self.applied_after is not None and self.latest_calls > self.applied_after:
            return {**self.seen, self.applied_key: SeenRecord("applied", None, None, 0, ())}
        return dict(self.seen)

    def record(self, run_id: str, key: str, row: OutcomeRecord) -> None:
        old = self.seen.get(key)
        retries = (old.retries if old else 0) + (1 if row.outcome == "failed" else 0)
        if old is not None and old.outcome == "applied":
            return
        if row.outcome == "parked":  # a repeated park of the run is re-inserted as the newest row, like SQLite
            self.rows = [(r, k, o) for r, k, o in self.rows if (r, k, o.outcome) != (run_id, key, "parked")]
        elif row.outcome != "failed" and any((r, k, o.outcome) == (run_id, key, row.outcome) for r, k, o in self.rows):
            return  # the UNIQUE (run_id, posting_key, outcome) rule of the SQLite store drops a repeat
        self.seen[key] = SeenRecord(row.outcome, row.reason, row.stamp, retries, row.documents)
        self.rows.append((run_id, key, row))

    def parked(self) -> list[ParkedRecord]:
        return [
            ParkedRecord(key, rec.reason, bool(rec.docs), rec.docs)
            for key, rec in self.seen.items()
            if rec.outcome == "parked"
        ]


def synthetic_pair(job_id: str) -> DocumentPair:
    """The stored pair whose texts are the files the fake tailors record (resume.txt, letter.txt): sha256 matches."""
    resume = Document(kind="resume", revision=1, text="Synthetic résumé", flags=())
    letter = Document(kind="letter", revision=1, text="Synthetic letter", flags=())
    return DocumentPair(job_id=job_id, resume=resume, letter=letter)


class FakeResolver:
    """A ResolvePort that lists parked records, batches one question per missing label and records closes."""

    def __init__(self) -> None:
        self.closed: list[str] = []
        self.asked: list[tuple[str, ...]] = []
        self.held: dict[str, Any] = {}

    def pending(self, parked: Any) -> list[Any]:
        return [
            {
                "job_key": p.job_key,
                "employer": p.employer,
                "reasons": [p.reason] if p.reason else [],
                "resumable": p.resumable,
            }
            for p in parked
        ]

    def hold(self, item: Any) -> None:
        self.held[item.job.job_id] = item

    def questions(self, selected: Any) -> list[Any]:
        items = [self.held[s] if isinstance(s, str) else s for s in selected]
        self.asked.append(tuple(label for item in items for label in item.questions))
        return [
            {"id": f"Example|{label}", "scope": "Example", "label": label, "choices": []}
            for item in items
            for label in item.questions
        ]

    def close(self, key: str) -> None:
        self.closed.append(key)


class OSErrorExtractor:
    async def extract(self, chunks: JobChunks) -> JobModel:
        raise OSError("model socket closed")


def graph_fakes() -> _Fakes:
    return _Fakes([posting("good")])


def failing_ports(fakes: _Fakes, closed: list[int]) -> PipelinePorts:
    return replace(fakes.ports(), extractor=OSErrorExtractor(), close=lambda: closed.append(1))


class FakePage:
    """An opaque page handle: the tests only compare identity."""


class FakeSession:
    """A driver-held session that opens one page per posting and counts the opens."""

    def __init__(self) -> None:
        self.pages: dict[str, FakePage] = {}
        self.opened: list[str] = []
        self._scratch: dict[str, PostingScratch] = {}

    def page(self, job_key: str) -> Any:
        return self.pages.get(job_key)

    def open_page(self, job_key: str, url: str) -> Any:
        self.opened.append(url)
        return self.pages.setdefault(job_key, FakePage())

    def scratch(self, job_key: str) -> PostingScratch | None:
        return self._scratch.get(job_key)

    def keep(self, job_key: str, scratch: PostingScratch) -> None:
        self._scratch[job_key] = scratch

    def close(self) -> None:
        self.pages.clear()


class ScriptedHandler:
    """An InterruptHandler that answers by payload kind from scripted lists and records every payload."""

    def __init__(self, **answers: list[Any]) -> None:
        self.answers = {kind: list(values) for kind, values in answers.items()}
        self.payloads: list[Mapping[str, Any]] = []

    def __call__(self, payload: Any) -> Any:
        self.payloads.append(payload)
        return self.answers[payload["kind"]].pop(0)

    def kinds(self) -> list[str]:
        return [p["kind"] for p in self.payloads]


@dataclass
class ScriptedSteps:
    """A FormStepPort that returns scripted fill statuses and counts every click."""

    script: list[str]
    submits: list[str] = field(default_factory=list)
    clicks: int = 0
    fills: list[tuple[object, FormCursor | None, bool]] = field(default_factory=list)
    submit_status: str = "applied"

    async def fill(
        self,
        page: Any,
        job: Job,
        pair: Any,
        cursor: FormCursor | None,
        *,
        resume_path: str,
        letter_path: str | None = None,
        recheck: bool = False,
        resume_context: str | None = None,
    ) -> FillStep:
        self.fills.append((page, cursor, recheck))
        status = self.script.pop(0)
        base = cursor or FormCursor(job.job_id, 0, (), "open", None)
        phase = {"captcha": "captcha", "review": "review", "auto_submit": "submitting"}.get(status, "filling")
        reasons = ("MISSING:Social security number",) if status == "parked" else ()
        return FillStep(status, replace(base, phase=phase), reasons, 1)  # type: ignore[arg-type]

    async def submit(self, page: Any, cursor: FormCursor) -> SubmitStep:
        self.clicks += 1
        self.submits.append(cursor.job_key)
        return SubmitStep(self.submit_status)  # type: ignore[arg-type]


class _MemAccounts:
    def __init__(self) -> None:
        self.saved: dict[str, tuple[str, str]] = {}

    def account(self, site: str) -> tuple[str, str] | None:
        return self.saved.get(site)

    def save_account(self, site: str, email: str, keychain_ref: str) -> None:
        self.saved[site] = (email, keychain_ref)


class _MemKeys(dict[str, str]):
    def set(self, ref: str, secret: str) -> None:
        self[ref] = secret


class _NoMail:
    async def message(self, site: str, purpose: str) -> str | None:
        return None


async def _no_pause(_: str) -> bool:
    return False


class PageErrorForm:
    """A form port whose site needs an account, driven by the real `AccountService` (D4).

    The first `ok_first` calls apply; later ones raise `PageError` at the register or login click while
    `fails` lasts, then apply. Registration happens once only if the service saves the credential before the raise.
    """

    def __init__(self, *, fails: int, ok_first: int = 0) -> None:
        self.fails, self.ok_first = fails, ok_first
        self.registrations = self.logins = self.calls = 0
        self.service = AccountService(accounts=_MemAccounts(), keys=_MemKeys(), mail=_NoMail(), pause=_no_pause)

    async def snapshot(self) -> PageSnapshot:
        return PageSnapshot()

    async def auth(self, action: str, *args: str) -> str:
        if action == "register":
            self.registrations += 1
        elif action == "login":
            self.logins += 1
        if self.calls > self.ok_first and self.fails > 0:
            self.fails -= 1
            raise PageError("browser_error", "click" if action == "register" else "fill", None)
        return "ok"

    async def __call__(self, job: Job, key: str) -> FormOutcome:
        self.calls += 1
        await self.service.access("jobs.example.test", "mina@example.test", cast(PagePort, self))
        return FormOutcome("applied")


def interactive_ports(
    fakes: _Fakes,
    handler: ScriptedHandler,
    steps: ScriptedSteps,
    session: FakeSession,
    **overrides: Any,
) -> PipelinePorts:
    """The P2 wiring: a gated tailor that returns a pair, the step API, a session and an interrupt handler."""

    async def tailor(job: Job) -> TailoredPosting:
        fakes.tailored.append(job)
        files = {"resume.txt": "Synthetic résumé", "letter.txt": "Synthetic letter"}
        return TailoredPosting(files, (), (), "passed", (), 0, pair=make_pair(job.job_id))

    overrides.setdefault("submit_ledger", FakeSubmitLedger())
    base: Callable[..., PipelinePorts] = replace
    return base(
        fakes.ports(), tailor=tailor, interrupts=handler, form_steps=steps, session=session, **overrides
    )


class FakeSubmitLedger:
    """An in-memory SubmitLedger with the production rule: one attempt per posting, in any run (D22, A20)."""

    def __init__(self) -> None:
        self.postings: set[str] = set()

    def reserve(self, idem_key: str, run_id: str, key: str) -> bool:
        if key in self.postings:
            return False
        self.postings.add(key)
        return True


def stored_reader(files: Mapping[tuple[str, str], Any]) -> Callable[[str, str], bytes | None]:
    """A `PipelinePorts.read` over the dict the fakes write into: bytes as the production writer stores them."""

    def read(key: str, name: str) -> bytes | None:
        data = files.get((key, name))
        if data is None:
            return None
        if isinstance(data, bytes):
            return data
        return (data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2)).encode("utf-8")

    return read
