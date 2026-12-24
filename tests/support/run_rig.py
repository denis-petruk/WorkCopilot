"""The whole search offline: a fake board, a scripted NVIDIA wire, a fake form page and a stand-in for the owner."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest

from job_automation.entrypoints import _search, bootstrap
from job_automation.entrypoints._search import Ending
from job_automation.entrypoints.config import AppSettings
from job_automation.infrastructure.storage.outcome_repo import SQLiteOutcomeStore
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.jobs.domain.models import Job
from job_automation.orchestration.run_ports import Documents, RunEvent
from job_automation.shared import llm_retry
from tests.support.forms_rig import _KNOWN, _form
from tests.support.html_page import HtmlPage
from tests.support.offline import board_row, seeded_database
from tests.support.sample_data import sample_tailor_case
from tests.support.scripted_wire import install, reply, schema_of

WHY = '<label for="why">Why us?</label><textarea id="why" required></textarea>'
CV = '<label for="cv">Resume</label><input id="cv" type="file" required>'
SENT = ("applied", "OWNER_SUBMITTED")


@dataclass
class ClickedPage(HtmlPage):
    """A form page that shows a confirmation only after the owner's own click, and only once it was armed."""

    armed: bool = False
    clicked_by_owner: bool = False
    clicks: int = 0  # by auto submit
    confirms: bool = True
    uploaded: list[bytes] = field(default_factory=list)
    visible: bool = False

    async def upload(self, field_id: str, path: str) -> None:
        self.uploaded.append(Path(path).read_bytes())
        await super().upload(field_id, path)

    async def arm_confirmation(self) -> None:
        assert not self.clicked_by_owner  # armed before the owner can click
        self.armed = True

    async def submitted(self) -> bool:
        return self.armed and (self.clicked_by_owner or self.clicks == 1 and self.confirms)

    async def submit(self) -> None:
        self.clicks += 1


class Wire:
    """The NVIDIA endpoint: good answers, unless ``fault`` returns another reply for a request."""

    def __init__(self, ticks: Mapping[str, str] | None = None) -> None:
        self.requests: list[str] = []
        self.ticks = ticks or {}
        self.fault: Callable[[str, str], httpx.Response | None] = lambda schema, text: None

    def __call__(self, req: httpx.Request) -> httpx.Response:
        text = req.content.decode()
        self.requests.append(text)
        schema = schema_of(json.loads(text))
        if (bad := self.fault(schema, text)) is not None:
            return bad
        return reply({"content": json.dumps(self.answer(schema))})

    def answer(self, schema: str) -> Any:
        if schema == "JobModel":
            return {"required_skills": [{"name": "Python", "shown_by": "Python"}], "score": 80}
        if schema == "_DraftDTO":
            return sample_tailor_case()["responses"][0]
        if schema == "_LetterDTO":
            return {"letter": "Still short."}
        said = {"why": "I enjoy building reliable services.", **self.ticks}
        return {"answers": [{"id": key, "value": value} for key, value in said.items()]}


class Owner:
    """Stands in for the person: approves the documents and clicks Submit in the page."""

    def __init__(self, page: Callable[[], ClickedPage]) -> None:
        self.page = page
        self.approvals: list[Documents] = []
        self.sent_here: list[int] = []  # applications to the same company, as shown at each approval
        self.handovers: list[tuple[str, ...]] = []  # what was still empty at each one
        self.decisions: list[bool] = []  # the next answers; then always approve
        self.click = True
        self.says_sent = True
        self.auto_submit = False
        self.at_submit: Callable[[], None] = lambda: None

    async def approve(self, job: Job, documents: Documents, sent_here: int) -> bool:
        self.approvals.append(documents)
        self.sent_here.append(sent_here)
        return self.decisions.pop(0) if self.decisions else True

    async def hand_over(
        self, job: Job, recheck: Sequence[str], submitted: Callable[[], Awaitable[bool]],
        submit: Callable[[], Awaitable[bool]], show: Callable[[], Awaitable[Sequence[str]]],
    ) -> bool:
        self.handovers.append(tuple(recheck if self.auto_submit else await show()))
        assert await submitted() is False  # nothing was clicked for the owner
        self.at_submit()
        if self.auto_submit:
            return await submit()
        if self.click:
            self.page().clicked_by_owner = True
        return self.says_sent


@dataclass
class RunRig:
    settings: AppSettings
    db: SQLiteDatabase
    wire: Wire
    owner: Owner
    pages: list[ClickedPage]
    rows: list[dict[str, Any]]
    waits: list[float]
    events: list[RunEvent] = field(default_factory=list)

    async def search(self, title: str = "Software Engineer", location: str = "CA") -> Ending:
        return await _search.search_jobs(self.settings, self.owner, self.events.append, title=title, location=location)

    def run(self, **where: str) -> Ending:
        return asyncio.run(self.search(**where))

    def outcomes(self) -> list[tuple[str, str | None]]:
        with self.db.transaction(write=False) as conn:
            rows = conn.execute("SELECT outcome, reason FROM posting_outcomes ORDER BY rowid").fetchall()
        return [(row[0], row[1]) for row in rows]

    def latest(self) -> list[tuple[str, str | None]]:
        store = SQLiteOutcomeStore(self.db)
        return [(seen.outcome, seen.reason) for seen in store.latest().values()]

    def said(self) -> str:
        return "\n".join(event.text for event in self.events)

    def traces(self) -> list[dict[str, Any]]:
        logs = sorted((self.settings.app_data_root / "traces").glob("*.jsonl"))
        return [json.loads(line) for log in logs for line in log.read_text(encoding="utf-8").splitlines()]


def run_rig(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, jobs: int = 1, extra: str = "", before: Sequence[str] = (),
    profile: dict[str, Any] | None = None, ticks: Mapping[str, str] | None = None, **settings: str,
) -> RunRig:
    """``extra`` is one more field of the form; ``before`` is shown in place of the form, page by page.
    ``ticks`` is what the model answers for the boxes of ``extra``."""
    root = tmp_path / "data"
    env = {"APP_DATA_ROOT": str(root), "NVIDIA_API_KEY": "fiction-secret",
           "TRACE": "1", "GREENHOUSE_BOARDS": "example", **settings}
    for name, value in env.items():
        monkeypatch.setenv(f"JOB_AGENT_{name}", value)
    db = seeded_database(root, profile)
    rows = [
        board_row("example", n, f"Software Engineer {n}", "Example Corp", f"Required: Python. Team {n}.")
        for n in range(1, jobs + 1)
    ]

    def board(request: httpx.Request) -> list[dict[str, Any]]:
        assert request.method == "GET" and str(request.url).startswith("https://boards-api.greenhouse.io/")
        return rows

    wire, waits, pages, open_windows = Wire(ticks), list[float](), list[ClickedPage](), list[str]()
    install(monkeypatch, wire, board)

    async def no_wait(seconds: float) -> None:
        waits.append(seconds)

    monkeypatch.setattr(llm_retry, "_sleep", no_wait)
    monkeypatch.setattr(_search, "BUSY_WAIT_S", 0.0)

    @asynccontextmanager
    async def chrome(settings: object, url: str, visible: bool) -> AsyncIterator[ClickedPage]:
        assert url.startswith("https://job-boards.greenhouse.io/example/jobs/")
        assert not open_windows  # the browser profile holds one Chrome at a time
        pages.append(ClickedPage([*before, _form(*_KNOWN, CV, WHY, extra, final=True)], visible=visible))
        open_windows.append(url)
        try:
            yield pages[-1]
        finally:
            open_windows.clear()

    monkeypatch.setattr(bootstrap, "open_chrome", chrome)
    return RunRig(AppSettings(), db, wire, Owner(lambda: pages[-1]), pages, rows, waits)
