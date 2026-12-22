"""`auto` end to end, offline: fake board, scripted NVIDIA wire, fake page and a stand-in for the owner."""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

import httpx
import pytest

from job_automation.entrypoints import _auto, _job_search, app, bootstrap
from job_automation.entrypoints._prompts import HandoffResult, RunEvent
from job_automation.entrypoints.config import AppSettings
from job_automation.infrastructure.llm.http_chat import NvidiaLLMAdapter
from job_automation.infrastructure.locking.local_lock import AdvisoryLock
from job_automation.infrastructure.storage.skill_repo import SQLiteSkillRepository
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.jobs.ports import ReviewCancelled
from job_automation.shared import llm_retry
from job_automation.skills.application.service import SkillCatalogService
from job_automation.tailoring.application.service import Decision
from job_automation.tailoring.domain.documents import DocumentPair
from tests.support.forms_rig import _KNOWN, _form
from tests.support.html_page import HtmlPage
from tests.support.offline import seed_candidate
from tests.support.sample_data import make_pair, sample_tailor_case

_WHY = '<label for="why">Why us?</label><textarea id="why" required></textarea>'
_CV = '<label for="cv">Resume</label><input id="cv" type="file" required>'
_REF = '<label for="ref">Who referred you to us?</label><input id="ref" type="text" required>'
_CERTIFY = '<label for="ok">I certify that the information is true.</label><input id="ok" type="checkbox" required>'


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

    def __call__(self, req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        self.requests.append(req.content.decode())
        if self.limit(len(self.requests)):
            return httpx.Response(429, headers={"Retry-After": "7"})
        if "tools" in body:
            first = not any(m.get("role") == "tool" for m in body["messages"])
            call = {"id": "c1", "type": "function",
                    "function": {"name": "draft_open_response", "arguments": json.dumps({"field_ids": ["why"]})}}
            message = {"content": "", "tool_calls": [call]} if first else {"content": "Done."}
            return _reply(message)
        fmt = body.get("response_format") or {}
        if fmt.get("type") == "json_schema":
            schema = fmt["json_schema"]["name"]
        else:
            shape = json.loads(body["messages"][0]["content"].split("matching this schema: ", 1)[1])
            props = set(shape["properties"])
            schema = ("JobModelExtraction" if "required_skills" in props else "_DraftDTO" if "resume" in props
                      else "_LetterDTO" if props == {"letter"} else "form")
        if schema == "JobModelExtraction":
            content: Any = {"required_skills": [{"name": "Python"}]}
        elif schema == "_DraftDTO":
            content = sample_tailor_case()["responses"][0]
            if self.letter_too_short:
                content["letter"] = "Too short."
        elif schema == "_LetterDTO":
            content = {"letter": "Still short."}
        else:
            content = {"answers": [{"id": "why", "value": "I enjoy building reliable services."}]}
        return _reply({"content": json.dumps(content)})


def _reply(message: dict[str, Any]) -> httpx.Response:
    usage = {"prompt_tokens": 8, "completion_tokens": 5}
    return httpx.Response(200, json={"choices": [{"message": message}], "usage": usage})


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
        assert reason == "CAPTCHA" and not page.filled and not page.clicks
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
        return _auto.run_auto(
            self.settings, self.owner, self.events.append, stop or threading.Event(), title="Software Engineer",
            location="CA", greenhouse_board="example", sleep=self.pauses.append, **options,
        )

    def outcomes(self) -> list[tuple[str, str | None]]:
        with self.db.transaction(write=False) as conn:
            rows = conn.execute("SELECT outcome, reason FROM posting_outcomes ORDER BY rowid").fetchall()
        return [(row[0], row[1]) for row in rows]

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
    db = SQLiteDatabase(root / "application.db")
    db.apply_migrations()
    seed_candidate(db, profile)
    SkillCatalogService(SQLiteSkillRepository(db)).ensure_seeded()
    rows = [
        {"id": n, "title": f"Software Engineer {n}", "company_name": "Example Corp",
         "location": {"name": "Remote - Canada"}, "content": f"Required: Python. Team {n}.",
         "absolute_url": f"https://job-boards.greenhouse.io/example/jobs/{n}"}
        for n in range(1, jobs + 1)
    ]  # fmt: skip

    async def board(self: object, request: httpx.Request) -> httpx.Response:
        assert request.method == "GET" and str(request.url).startswith("https://boards-api.greenhouse.io/")
        return httpx.Response(200, json={"jobs": rows})

    wire, waits = _Wire(), list[float]()
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", board)
    transport = httpx.MockTransport(wire)
    monkeypatch.setattr(
        bootstrap, "NvidiaLLMAdapter",
        partial(NvidiaLLMAdapter, async_transport=transport, sync_transport=transport),
    )

    async def no_wait(seconds: float) -> None:
        waits.append(seconds)

    monkeypatch.setattr(llm_retry, "_async_sleep", no_wait)
    monkeypatch.setattr(llm_retry, "_sleep", waits.append)
    pages: list[_Page] = []

    @asynccontextmanager
    async def browser(settings: object, job: object, text: str, *, resume_pdf: Path | None = None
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

    assert rig.finished().startswith("Nothing left")
    assert rig.waits == [7.0]  # waited as told, then carried on
    assert rig.owner.handoffs == 2 and len(rig.owner.reviews) == 2
    assert [o for o in rig.outcomes() if o[0] == "applied"] == [("applied", "OWNER_SUBMITTED")] * 2
    assert not any(o == ("failed", "RETRY_LIMIT") for o in rig.outcomes())
    assert sum(page.clicks for page in rig.pages) == 0  # no code path clicked Submit
    kinds = [event.kind for event in rig.events]
    assert kinds.count("cycle") == 2 and kinds.count("submitted") == 2
    assert {"searching", "posting", "documents", "form", "waiting"} <= set(kinds)
    assert not any(word in event.text for event in rig.events for word in ("@", "Alex", "555"))

    assert rig.run() == 0  # run again: submitted postings are never offered a second time
    assert rig.owner.handoffs == 2 and len(rig.owner.reviews) == 2


def test_an_outage_pauses_the_run_and_uses_no_posting_retry(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = _rig(monkeypatch, tmp_path, jobs=1)
    rig.wire.limit = lambda number: True

    assert rig.run() == 1

    assert rig.outcomes() == []
    assert sum(rig.pauses) == sum(_auto.OUTAGE_WAITS)
    assert sum(e.kind == "waiting" and "Paused for" in e.text for e in rig.events) == len(_auto.OUTAGE_WAITS)
    assert "still not answering" in rig.finished()


def test_an_outage_during_form_filling_does_not_park_the_posting_for_good(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = _rig(monkeypatch, tmp_path, jobs=1)
    down = [True]
    rig.wire.limit = lambda number: down[0] and '"tools"' in rig.wire.requests[-1]

    def recover(seconds: float) -> None:
        down[0] = False

    code = _auto.run_auto(
        rig.settings, rig.owner, rig.events.append, threading.Event(), title="Software Engineer",
        location="CA", greenhouse_board="example", sleep=recover,
    )  # fmt: skip
    assert code == 0 and not down[0]
    assert [o for o in rig.outcomes() if o[0] == "applied"] == [("applied", "OWNER_SUBMITTED")]


def test_the_daily_cap_ends_the_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rig = _rig(monkeypatch, tmp_path, jobs=3, DAILY_APPLICATION_CAP="1")
    assert rig.run() == 0
    assert rig.owner.handoffs == 1 and "limit of 1" in rig.finished()
    assert rig.run() == 0  # the cap counts across restarts
    assert rig.owner.handoffs == 1


def test_stop_ends_the_run_before_anything_is_read(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rig = _rig(monkeypatch, tmp_path)
    stop = threading.Event()
    stop.set()
    assert rig.run(stop) == 0
    assert rig.wire.requests == [] and rig.outcomes() == []


def test_quitting_at_the_review_stops_and_records_nothing_against_the_job(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = _rig(monkeypatch, tmp_path)

    async def quit_(pair: DocumentPair) -> Decision:
        raise ReviewCancelled

    rig.owner.review = quit_  # type: ignore[method-assign]
    assert rig.run() == 0
    assert rig.finished() == "Stopped at your request."
    assert not any(outcome in ("applied", "skipped") for outcome, _ in rig.outcomes())


def test_a_skipped_job_is_not_offered_again(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rig = _rig(monkeypatch, tmp_path, jobs=1)
    rig.owner.decision = "skip"
    assert rig.run() == 0
    assert rig.outcomes() == [("skipped", "OWNER_SKIPPED")] and rig.pages == []
    assert not any("did not match" in event.text for event in rig.events), "the owner skipped it"
    assert rig.run() == 0 and len(rig.owner.reviews) == 1


def test_not_submitted_is_kept_aside(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rig = _rig(monkeypatch, tmp_path, jobs=1)
    rig.owner.click = False
    assert rig.run() == 0
    assert rig.outcomes()[-1] == ("parked", "NOT_SUBMITTED")
    assert rig.run() == 0 and rig.owner.handoffs == 1


def test_a_question_is_asked_during_the_run_and_the_form_continues(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = _rig(monkeypatch, tmp_path, jobs=1, extra=_REF)
    assert rig.run() == 0
    assert rig.owner.questions == ["Who referred you to us?"]
    assert any("asked after the others" in event.text for event in rig.events)  # the owner is told why the run moved on
    first_round = [event.text for event in rig.events[: [e.kind for e in rig.events].index("cycle")]]
    assert len(first_round) == len(set(first_round)), "a progress line is said once per round"
    assert rig.pages[-1].values["ref"] == "A synthetic friend"
    assert [o for o in rig.outcomes() if o[0] == "applied"] == [("applied", "OWNER_SUBMITTED")]
    assert all("synthetic friend" not in request for request in rig.wire.requests)


def test_an_unanswered_question_does_not_spin(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rig = _rig(monkeypatch, tmp_path, jobs=1, extra=_REF)
    rig.owner.answers = {}
    assert rig.run() == 0
    assert len(rig.owner.questions) == 1 and rig.owner.handoffs == 0


def test_failed_tailoring_offers_the_flagged_master_resume_and_no_invented_letter(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = _rig(monkeypatch, tmp_path, jobs=1)
    rig.wire.letter_too_short = True
    assert rig.run() == 0
    (pair,) = rig.owner.reviews
    assert pair.resume.flags == ("fallback_master_resume",)
    assert pair.letter.text == "" and pair.letter.flags == ("fallback_no_letter",)
    assert "## " in pair.resume.text
    assert any("master résumé" in event.text for event in rig.events)
    folder = rig.settings.app_data_root / "output"
    assert list(folder.rglob("resume.pdf")) and not list(folder.rglob("letter.pdf"))


def test_a_posting_that_always_fails_ends_the_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rig = _rig(monkeypatch, tmp_path, jobs=1)
    transport = httpx.MockTransport(lambda request: httpx.Response(400, json={}))
    monkeypatch.setattr(
        bootstrap, "NvidiaLLMAdapter",
        partial(NvidiaLLMAdapter, async_transport=transport, sync_transport=transport),
    )
    code = rig.run()
    assert sum(e.kind == "cycle" for e in rig.events) <= _auto.STALL_LIMIT + 2
    assert rig.owner.reviews == [] and code in (0, 1)


def test_an_unconfirmed_profile_stops_before_any_request_and_says_what_to_do(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = _rig(monkeypatch, tmp_path)
    with rig.db.transaction() as conn:
        conn.execute("UPDATE candidates SET intake_status = 'in_review', confirmed_at = NULL")
    assert rig.run() == 1
    assert "run `confirm`" in rig.finished() and rig.wire.requests == []


def test_another_active_run_is_refused(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rig = _rig(monkeypatch, tmp_path)
    lease = AdvisoryLock(rig.settings.app_data_root / "run.lock").try_acquire()
    assert lease is not None
    try:
        assert rig.run() == 1
        assert "Another run" in rig.finished() and rig.wire.requests == []
    finally:
        lease.release()


def test_a_captcha_waits_for_the_owner(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rig = _rig(monkeypatch, tmp_path, jobs=1, captcha=True)
    assert rig.run() == 0
    assert rig.owner.captchas == 1 and rig.owner.handoffs == 1
    assert [o for o in rig.outcomes() if o[0] == "applied"] == [("applied", "OWNER_SUBMITTED")]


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
    assert [o for o in rig.outcomes() if o[0] == "applied"] == [("applied", "OWNER_SUBMITTED")]


def test_watch_searches_again_until_stopped(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rig = _rig(monkeypatch, tmp_path, jobs=1)
    stop = threading.Event()

    def sleep(seconds: float) -> None:
        rig.pauses.append(seconds)
        if sum(rig.pauses) >= 120:
            stop.set()

    code = _auto.run_auto(
        rig.settings, rig.owner, rig.events.append, stop, title="Software Engineer", location="CA",
        greenhouse_board="example", watch_minutes=1, sleep=sleep,
    )  # fmt: skip
    assert code == 0 and sum(rig.pauses) == 120
    assert sum(event.kind == "searching" for event in rig.events) == 3 and rig.owner.handoffs == 1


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


@pytest.mark.parametrize(
    ("typed", "action"), [("a", "approve"), ("s", "skip"), ("l", "revise"), ("r", "revise")]
)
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


def test_a_certification_answered_by_the_owner_is_ticked_and_handed_over(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = _rig(monkeypatch, tmp_path, jobs=2, extra=_CERTIFY)
    question = "I certify that the information is true. — choose one: yes / no"
    rig.owner.answers = {question: "yes"}

    assert rig.run() == 0

    assert rig.owner.questions == [question, question]  # asked for each application, never carried over
    assert rig.owner.handoffs == 2
    assert [o for o in rig.outcomes() if o[0] == "applied"] == [("applied", "OWNER_SUBMITTED")] * 2
