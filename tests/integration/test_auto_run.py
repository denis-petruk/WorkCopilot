"""`auto` end to end, offline: fake board, scripted NVIDIA wire, fake page and a stand-in for the owner."""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest

from job_automation.entrypoints import _auto, _job_search, app, bootstrap
from job_automation.entrypoints._prompts import HandoffResult, RunEvent
from job_automation.entrypoints.config import AppSettings
from job_automation.infrastructure.locking.local_lock import AdvisoryLock
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.jobs.ports import ReviewCancelled
from job_automation.shared import llm_retry
from job_automation.tailoring.application.service import Decision
from job_automation.tailoring.domain.documents import DocumentPair
from tests.support.forms_rig import _KNOWN, _form
from tests.support.html_page import HtmlPage
from tests.support.offline import board_row, seeded_database
from tests.support.sample_data import make_pair, sample_tailor_case
from tests.support.scripted_wire import draft_open_answer, install, reply, schema_of

_WHY = '<label for="why">Why us?</label><textarea id="why" required></textarea>'
_CV = '<label for="cv">Resume</label><input id="cv" type="file" required>'
_REF = '<label for="ref">Who referred you to us?</label><input id="ref" type="text" required>'
_CERTIFY = '<label for="ok">I certify that the information is true.</label><input id="ok" type="checkbox" required>'
_APPLIED = ("applied", "OWNER_SUBMITTED")


@dataclass
class _Page(HtmlPage):
    """A form page that shows a confirmation only after the owner's own click, and only once it was armed."""

    armed: bool = False
    clicked_by_owner: bool = False

    async def arm_confirmation(self) -> None:
        assert not self.clicked_by_owner  # armed before the owner can click
        self.armed = True

    async def submitted(self) -> bool:
        return self.armed and self.clicked_by_owner


class _Wire:
    """The NVIDIA endpoint: scripted answers, plus rate limits or bad output when a test asks for them."""

    def __init__(self) -> None:
        self.requests: list[str] = []
        self.limit: Callable[[int], bool] = lambda number: False
        self.letter_too_short = False
        self.status = 200

    def __call__(self, req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        self.requests.append(req.content.decode())
        if self.status != 200:
            return httpx.Response(self.status, json={})
        if self.limit(len(self.requests)):
            return httpx.Response(429, headers={"Retry-After": "7"})
        if "tools" in body:
            return draft_open_answer(body)
        schema = schema_of(body)
        content: Any = {"answers": [{"id": "why", "value": "I enjoy building reliable services."}]}
        if schema == "JobModelExtraction":
            content = {"required_skills": [{"name": "Python"}]}
        elif schema == "_DraftDTO":
            content = sample_tailor_case()["responses"][0]
            if self.letter_too_short:
                content["letter"] = "Too short."
        elif schema == "_LetterDTO":
            content = {"letter": "Still short."}
        return reply({"content": json.dumps(content)})


class _Owner:
    """Stands in for the person: approves, answers, and clicks Submit in the page."""

    def __init__(self, page: Callable[[], _Page]) -> None:
        self.page = page
        self.reviews: list[DocumentPair] = []
        self.questions: list[str] = []
        self.handoffs = 0
        self.captchas = 0
        self.decision = "approve"
        self.click = True
        self.answers = {"Who referred you to us?": "A synthetic friend"}

    async def review(self, pair: DocumentPair) -> Decision:
        self.reviews.append(pair)
        return Decision(self.decision)  # type: ignore[arg-type]  # the test picks approve or skip

    async def pause(self, reason: str) -> bool:
        page = self.page()
        assert reason == "CAPTCHA" and not page.filled
        self.captchas += 1
        page.index = 1  # the page changed by the person, not by the program
        return True

    async def select(self, parked: list[Any]) -> dict[str, list[str]]:
        raise AssertionError("auto picks what to reopen itself")

    async def ask(self, question: Any) -> str:
        self.questions.append(question["label"])
        return self.answers.get(question["label"], "")

    async def handoff(self, job_key: str, submitted: Callable[[], bool]) -> HandoffResult:
        self.handoffs += 1
        assert submitted() is False  # nothing was clicked for the owner
        if not self.click:
            return "not_submitted"
        self.page().clicked_by_owner = True
        return "submitted" if submitted() else "not_submitted"


@dataclass
class _Rig:
    settings: AppSettings
    db: SQLiteDatabase
    wire: _Wire
    owner: _Owner
    pages: list[_Page]
    events: list[RunEvent]
    waits: list[float]
    pauses: list[float]
    rows: list[dict[str, Any]]

    def run(self, stop: threading.Event | None = None, **options: Any) -> int:
        options.setdefault("sleep", self.pauses.append)
        return _auto.run_auto(
            self.settings, self.owner, self.events.append, stop or threading.Event(), title="Software Engineer",
            location="CA", greenhouse_board="example", **options,
        )  # fmt: skip

    def outcomes(self) -> list[tuple[str, str | None]]:
        with self.db.transaction(write=False) as conn:
            rows = conn.execute("SELECT outcome, reason FROM posting_outcomes ORDER BY rowid").fetchall()
        return [(row[0], row[1]) for row in rows]

    def applied(self) -> list[tuple[str, str | None]]:
        return [outcome for outcome in self.outcomes() if outcome[0] == "applied"]

    def finished(self) -> str:
        assert self.events[-1].kind == "finished"
        return self.events[-1].text


def _rig(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, jobs: int = 2, extra: str = "", captcha: bool = False,
    profile: dict[str, Any] | None = None, **settings: str,
) -> _Rig:
    root = tmp_path / "data"
    env = {"APP_DATA_ROOT": str(root), "NVIDIA_API_KEY": "fiction-secret", "TRACE": "1", **settings}
    for name, value in env.items():
        monkeypatch.setenv(f"JOB_AGENT_{name}", value)
    for name in ("JOB_AGENT_LLM_PROVIDER", "LLM_PROVIDER"):
        monkeypatch.delenv(name, raising=False)
    db = seeded_database(root, profile)
    rows = [
        board_row("example", n, f"Software Engineer {n}", "Example Corp", f"Required: Python. Team {n}.")
        for n in range(1, jobs + 1)
    ]

    def board(request: httpx.Request) -> list[dict[str, Any]]:
        assert request.method == "GET" and str(request.url).startswith("https://boards-api.greenhouse.io/")
        return rows

    wire, waits = _Wire(), list[float]()
    install(monkeypatch, wire, board)

    async def no_wait(seconds: float) -> None:
        waits.append(seconds)

    monkeypatch.setattr(llm_retry, "_async_sleep", no_wait)
    monkeypatch.setattr(llm_retry, "_sleep", waits.append)
    pages: list[_Page] = []

    @asynccontextmanager
    async def browser(settings: object, job: object, *, resume_pdf: Path | None = None
                      ) -> AsyncIterator[tuple[_Page, str]]:
        challenge = ['<div class="g-recaptcha"></div>'] if captcha else []
        pages.append(_Page([*challenge, _form(*_KNOWN, _CV, _WHY, extra, final=True)]))
        yield pages[-1], str(resume_pdf)

    monkeypatch.setattr(_job_search, "_browser", browser)
    return _Rig(AppSettings(), db, wire, _Owner(lambda: pages[-1]), pages, [], waits, [], rows)


def test_two_cycles_to_nothing_left_with_a_rate_limit_and_the_owners_click(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = _rig(monkeypatch, tmp_path)
    rig.wire.limit = lambda number: number == 4  # one 429 in the middle of the run

    assert rig.run() == 0

    assert rig.finished().startswith("That’s all of them")
    assert rig.waits == [7.0]  # waited as told, then carried on
    assert rig.owner.handoffs == 2 and len(rig.owner.reviews) == 2
    assert rig.applied() == [_APPLIED] * 2 and ("failed", "RETRY_LIMIT") not in rig.outcomes()
    kinds = [event.kind for event in rig.events]
    assert kinds.count("cycle") == 2 and kinds.count("submitted") == 2
    assert {"searching", "posting", "documents", "form", "waiting"} <= set(kinds)
    assert not any(word in event.text for event in rig.events for word in ("@", "Alex", "555"))

    assert rig.run() == 0  # run again: submitted postings are never offered a second time
    assert rig.owner.handoffs == 2 and len(rig.owner.reviews) == 2


@pytest.mark.parametrize("during", ["everything", "the_form"])
def test_an_outage_pauses_the_run_and_uses_no_posting_retry(
    during: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = _rig(monkeypatch, tmp_path, jobs=1)
    down = [True]
    in_form = during == "the_form"
    rig.wire.limit = lambda number: down[0] and (not in_form or '"tools"' in rig.wire.requests[-1])

    def sleep(seconds: float) -> None:
        rig.pauses.append(seconds)
        down[0] = not in_form

    assert rig.run(sleep=sleep) == (0 if in_form else 1)

    if in_form:  # the posting is not parked for good
        assert rig.applied() == [_APPLIED]
        return
    assert rig.outcomes() == [] and sum(rig.pauses) == sum(_auto.OUTAGE_WAITS)
    assert sum(e.kind == "waiting" and "Waiting" in e.text for e in rig.events) == len(_auto.OUTAGE_WAITS)
    assert "Still no answer" in rig.finished()


def test_the_daily_cap_ends_the_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rig = _rig(monkeypatch, tmp_path, jobs=3, DAILY_APPLICATION_CAP="1")
    assert rig.run() == 0
    assert rig.owner.handoffs == 1 and "1 sent today" in rig.finished()
    assert rig.run() == 0  # the cap counts across restarts
    assert rig.owner.handoffs == 1


@pytest.mark.parametrize(
    ("choice", "recorded", "handoffs"),
    [("stop", [], 0), ("quit", [], 0), ("skip", [("skipped", "OWNER_SKIPPED")], 0),
     ("not_submitted", [("parked", "NOT_SUBMITTED")], 1)],
)  # fmt: skip
def test_the_owners_refusal_is_final(
    choice: str, recorded: list[tuple[str, str]], handoffs: int, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = _rig(monkeypatch, tmp_path, jobs=1)
    stop = threading.Event()
    real = rig.owner.review

    async def quit_(pair: DocumentPair) -> Decision:
        raise ReviewCancelled

    if choice == "stop":
        stop.set()
    elif choice == "quit":
        rig.owner.review = quit_  # type: ignore[method-assign]
    rig.owner.decision, rig.owner.click = "skip" if choice == "skip" else "approve", False

    assert rig.run(stop) == 0

    assert rig.outcomes()[-1:] == recorded and rig.owner.handoffs == handoffs
    if choice == "stop":
        assert rig.wire.requests == []
    elif choice == "quit":  # nothing is recorded against the job
        assert rig.finished() == "Stopped, like you asked."
    else:  # not offered again, and a skip is not reported as a mismatch
        assert not any("did not match" in event.text for event in rig.events)
        rig.owner.review = real  # type: ignore[method-assign]
        assert rig.run() == 0 and len(rig.owner.reviews) == 1 and rig.owner.handoffs == handoffs


@pytest.mark.parametrize("answer", ["A synthetic friend", ""])
def test_a_question_is_asked_once_during_the_run(
    answer: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = _rig(monkeypatch, tmp_path, jobs=1, extra=_REF)
    rig.owner.answers = {"Who referred you to us?": answer}

    assert rig.run() == 0

    assert rig.owner.questions == ["Who referred you to us?"]
    assert rig.owner.handoffs == bool(answer) and rig.applied() == [_APPLIED] * bool(answer)
    assert all("synthetic friend" not in request for request in rig.wire.requests)
    if answer:
        assert rig.pages[-1].values["ref"] == answer
        assert any("come up in a bit" in event.text for event in rig.events)  # why the run moved on
        first_round = [event.text for event in rig.events[: [e.kind for e in rig.events].index("cycle")]]
        assert len(first_round) == len(set(first_round)), "a progress line is said once per round"


def test_a_letter_that_stays_too_short_costs_the_job_and_nothing_is_shown_in_its_place(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = _rig(monkeypatch, tmp_path, jobs=1)
    rig.wire.letter_too_short = True
    assert rig.run() == 0
    assert rig.owner.reviews == [] and rig.owner.handoffs == 0
    assert any("Skipped" in event.text and "too little of it" in event.text for event in rig.events)


def test_documents_that_cannot_be_printed_cost_the_job_and_not_the_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def refuse(*args: object, **kwargs: object) -> bytes:
        raise ValueError("run:pdf_failed:too_long")

    rig = _rig(monkeypatch, tmp_path, jobs=2)
    monkeypatch.setattr(bootstrap, "render_letter_pdf", refuse)
    assert rig.run() == 0
    assert rig.owner.reviews == [] and sum("does not fit one page" in event.text for event in rig.events) >= 2


def test_a_posting_that_always_fails_ends_the_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rig = _rig(monkeypatch, tmp_path, jobs=1)
    rig.wire.status = 400
    assert rig.run() in (0, 1)
    assert sum(e.kind == "cycle" for e in rig.events) <= _auto.STALL_LIMIT + 2 and rig.owner.reviews == []


@pytest.mark.parametrize(("blocker", "said"), [("unconfirmed", "not confirmed yet"), ("locked", "already running")])
def test_a_run_that_may_not_start_says_why_and_sends_nothing(
    blocker: str, said: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = _rig(monkeypatch, tmp_path)
    lease = None
    if blocker == "locked":
        lease = AdvisoryLock(rig.settings.app_data_root / "run.lock").try_acquire()
        assert lease is not None
    else:
        with rig.db.transaction() as conn:
            conn.execute("UPDATE candidates SET intake_status = 'in_review', confirmed_at = NULL")
    try:
        assert rig.run() == 1
        assert said in rig.finished() and rig.wire.requests == []
    finally:
        if lease:
            lease.release()


def test_a_captcha_waits_for_the_owner(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rig = _rig(monkeypatch, tmp_path, jobs=1, captcha=True)
    assert rig.run() == 0
    assert rig.owner.captchas == 1 and rig.owner.handoffs == 1 and rig.applied() == [_APPLIED]


def test_missing_work_authorization_is_asked_before_scoring_and_needs_a_yes_or_no(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = _rig(monkeypatch, tmp_path, jobs=1, profile={"work_authorizations": []})
    answers = iter(["probably", "yes", "no"])

    async def ask(question: Any) -> str:
        assert rig.wire.requests == []  # asked first, and never of a model
        rig.owner.questions.append(question["label"])
        return next(answers)

    rig.owner.ask = ask  # type: ignore[method-assign]
    assert rig.run() == 0
    assert len(rig.owner.questions) == 3 and "sponsor" in rig.owner.questions[-1].lower()
    assert rig.applied() == [_APPLIED]


def test_a_certification_is_asked_for_each_application_and_never_carried_over(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = _rig(monkeypatch, tmp_path, jobs=2, extra=_CERTIFY)
    question = "I certify that the information is true. — choose one: yes / no"
    rig.owner.answers = {question: "yes"}
    assert rig.run() == 0
    assert rig.owner.questions == [question, question]
    assert rig.owner.handoffs == 2 and rig.applied() == [_APPLIED] * 2


def test_watch_searches_again_until_stopped(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rig = _rig(monkeypatch, tmp_path, jobs=1)
    stop = threading.Event()

    def sleep(seconds: float) -> None:
        rig.pauses.append(seconds)
        if sum(rig.pauses) >= 120:
            stop.set()

    assert rig.run(stop, watch_minutes=1, sleep=sleep) == 0
    assert sum(rig.pauses) == 120 and rig.owner.handoffs == 1
    assert sum(event.kind == "searching" for event in rig.events) == 3


def test_the_auto_command_passes_its_options(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []

    def run_auto(settings: object, prompts: object, on_event: object, stop: object, **options: Any) -> int:
        assert isinstance(prompts, _auto.TerminalPrompts)
        seen.append(options)
        return 0

    monkeypatch.setattr(_auto, "run_auto", run_auto)
    assert app.main(["auto", "--watch", "30", "--location", "CA"]) == 0
    assert seen == [{"title": "", "location": "CA", "greenhouse_board": None, "watch_minutes": 30.0}]
    assert app.main(["auto", "--watch", "0"]) == 2 and len(seen) == 1


@pytest.mark.parametrize(("typed", "action"), [("a", "approve"), ("s", "skip"), ("l", "revise"), ("r", "revise")])
def test_terminal_review_choices(
    monkeypatch: pytest.MonkeyPatch, typed: str, action: str, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(_job_search, "_ask", lambda _: typed)
    decision = asyncio.run(_auto.TerminalPrompts().review(make_pair("job")))
    assert decision.action == action and "COVER LETTER" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("seen", "typed", "result"),
    [(True, [""], "submitted"), (False, ["", "n"], "not_submitted"), (False, ["", "y"], "submitted"),
     (False, ["s"], "stop")],
)  # fmt: skip
def test_terminal_handoff_never_assumes_a_submit(
    monkeypatch: pytest.MonkeyPatch, seen: bool, typed: list[str], result: str
) -> None:
    answers = iter(typed)
    monkeypatch.setattr(_job_search, "_ask", lambda _: next(answers))
    assert asyncio.run(_auto.TerminalPrompts().handoff("job", lambda: seen)) == result
