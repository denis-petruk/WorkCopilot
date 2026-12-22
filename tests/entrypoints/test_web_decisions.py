"""Each question the run asks reaches the page and each answer reaches the run; the page's other panels too."""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from job_automation.candidate.domain.models import Candidate, WorkAuthorization
from job_automation.entrypoints import _auto, _intake, _set_aside, _web_owner
from job_automation.entrypoints._prompts import OwnerPrompts, RunEvent
from job_automation.entrypoints._web_run import RunController, WebPrompts
from job_automation.entrypoints.config import AppSettings
from job_automation.forms.application.service import FillStep, FormCursor
from job_automation.forms.domain.fill import GENERAL
from job_automation.infrastructure.storage.form_repo import FileFormRepository
from job_automation.jobs.ports import ReviewCancelled
from job_automation.tailoring.application.service import Decision
from tests.support.sample_data import build_candidate, build_job, make_pair, sample_forms_candidate
from tests.support.web_rig import HOSTILE, KEY, Page, ScriptedRun, pair, serving


@pytest.fixture
def run() -> ScriptedRun:
    return ScriptedRun()


@pytest.fixture
def page(monkeypatch: pytest.MonkeyPatch, run: ScriptedRun) -> Iterator[Page]:
    with serving(monkeypatch, run) as running:
        running.request("POST", "/api/key", {"key": KEY})
        running.server.candidate = {"loaded": True, "ready": True}
        status, _, body = running.request("POST", "/api/start", {"title": "Python Developer", "location": "CA"})
        assert status == 200, body
        yield running


def _answer(page: Page, decision: dict[str, Any], value: dict[str, Any]) -> int:
    return page.request("POST", "/api/answer", {"id": decision["id"], "value": value})[0]


def test_every_decision_round_trips(page: Page, run: ScriptedRun) -> None:
    review = page.decision("review")
    assert review["files"] == ["letter.pdf", "resume.pdf"] and review["company"] == "Example Robotics"
    assert review["flags"] == [{
        "document": "Résumé", "text": "A number here is not in your profile. Check it.", "serious": False,
    }]  # fmt: skip
    status, headers, pdf = page.request("GET", f"/files/{review['id']}/resume.pdf")
    assert status == 200 and pdf.startswith(b"%PDF-") and headers["Content-Type"] == "application/pdf"
    assert page.request("GET", f"/files/{review['id']}/resume.pdf", token="")[0] == 401
    assert _answer(page, review, {"action": "submit"}) == 409  # not understood: the question stays open
    assert _answer(page, review, {"action": "revise", "kind": "letter"}) == 200

    ask = page.decision("ask")
    assert ask["label"] == "What salary do you expect?"
    assert _answer(page, review, {"action": "approve"}) == 409  # a stale answer changes nothing
    assert _answer(page, ask, {"answer": " 90000 "}) == 200
    assert _answer(page, page.decision("pause"), {"done": True}) == 200
    handoff = page.decision("handoff")
    assert _answer(page, handoff, {"result": "not_submitted"}) == 200
    select = page.decision("select")
    assert _answer(page, select, {"finish": ["j2", "unknown"], "close": ["j2"]}) == 200
    page.server.run.join(10)

    assert run.answers == {
        "review": Decision("revise", "letter"), "ask": "90000", "pause": True,
        "handoff": "not_submitted", "select": {"finish": ["j2"], "close": []},
    }  # fmt: skip
    state = page.state()["run"]
    assert state["status"] == "finished" and state["counts"] == {"postings": 2, "submitted": 1, "skipped": 1}
    assert state["events"][1]["title"] == HOSTILE  # sent as data; the page adds it as text


def test_handoff_returns_by_itself_when_the_owner_has_submitted(page: Page, run: ScriptedRun) -> None:
    _answer(page, page.decision("review"), {"action": "approve"})
    _answer(page, page.decision("ask"), {"answer": ""})
    _answer(page, page.decision("pause"), {"done": False})
    page.decision("handoff")
    run.submitted.set()
    page.decision("select")
    assert run.answers["handoff"] == "submitted" and run.answers["pause"] is False


def test_stop_releases_the_open_question(page: Page, run: ScriptedRun) -> None:
    page.decision("review")
    assert page.request("POST", "/api/stop", {})[0] == 200
    page.server.run.join(10)
    assert run.answers == {"cancelled": True}
    assert page.state()["decision"] is None and "Stopped" in page.state()["run"]["message"]


def test_stopped_prompts_cancel_without_waiting() -> None:
    stop = threading.Event()
    stop.set()
    prompts = WebPrompts(stop)

    async def go() -> None:
        assert await prompts.pause("CAPTCHA") is False and await prompts.ask({"label": "x"}) == ""
        assert await prompts.select([]) == {"finish": [], "close": []}
        assert await prompts.handoff("j1", lambda: False) == "stop"
        with pytest.raises(ReviewCancelled):
            await prompts.review(pair())

    asyncio.run(go())


def test_a_missing_or_crashing_run_is_reported_without_its_message() -> None:
    def missing() -> Any:
        raise ImportError("no module")

    with pytest.raises(Exception, match="does not include"):
        RunController(missing).start("", "CA")

    def crash(
        settings: object, prompts: OwnerPrompts, on_event: Callable[[RunEvent], None], stop: threading.Event,
        *, title: str = "", location: str = "",
    ) -> int:
        raise RuntimeError("secret detail about alex@example.test")

    controller = RunController(lambda: crash)
    controller.start("", "CA")
    controller.join(5)
    assert controller.state()["status"] == "failed" and "alex" not in controller.state()["message"]


@pytest.mark.parametrize(
    ("label", "scope", "note"),
    [
        ("I certify that the information is true. — choose one: yes / no", "Example Robotics",
         "Just for this application. It isn’t saved, so you’ll be asked again next time."),
        ("What salary do you expect?", "any employer",
         "It’s used whenever an employer asks this. You can change it in your saved answers."),
        ("Why this company?", "Example Robotics",
         "It’s only used for Example Robotics. You can change it in your saved answers."),
    ],
)  # fmt: skip
def test_the_note_under_a_question_says_if_the_answer_is_kept(
    monkeypatch: pytest.MonkeyPatch, label: str, scope: str, note: str
) -> None:
    def run(
        settings: object, prompts: OwnerPrompts, on_event: Callable[[RunEvent], None], stop: threading.Event,
        *, title: str = "", location: str = "",
    ) -> int:
        asyncio.run(prompts.ask({"id": "q", "scope": scope, "label": label, "choices": []}))
        return 0

    with serving(monkeypatch, run) as page:
        page.server.run.start("", "")
        assert page.decision("ask")["note"] == note


_ENTRY = _set_aside.SetAside(
    "abc123", "Developer", "Example Corp", "https://jobs.example.test/1", "You skipped it.", True
)


def test_the_page_lists_set_aside_jobs_and_reopens_them(monkeypatch: pytest.MonkeyPatch) -> None:
    listed, done = [_ENTRY], list[str]()
    monkeypatch.setattr(_set_aside, "set_aside", lambda _: list(listed))

    def act(settings: object, entry_id: str, action: str) -> None:
        if entry_id != _ENTRY.id or action not in ("again", "submitted"):
            raise KeyError(entry_id)
        done.append(action)
        listed.clear()

    monkeypatch.setattr(_set_aside, "act", act)
    with serving(monkeypatch, ScriptedRun()) as page:
        _set_aside_round_trip(page, done)


def _set_aside_round_trip(page: Page, done: list[str]) -> None:
    (job,) = json.loads(page.request("GET", "/api/set-aside")[2])["jobs"]
    assert (job["title"], job["why"], job["ask_submitted"]) == ("Developer", "You skipped it.", True)
    assert page.request("POST", "/api/set-aside", {"id": "other", "action": "again"})[0] == 400
    status, _, body = page.request("POST", "/api/set-aside", {"id": "abc123", "action": "again"})
    assert status == 200 and json.loads(body) == {"jobs": []} and done == ["again"]
    assert page.request("GET", "/api/set-aside", token="")[0] == 401


_SALARY = "what are your salary expectations (cad)? *"


def _answers(page: Page) -> list[dict[str, str]]:
    return list(json.loads(page.request("GET", "/api/answers")[2])["answers"])


def test_saved_answers_are_listed_with_their_scope_changed_and_removed(monkeypatch: pytest.MonkeyPatch) -> None:
    with serving(monkeypatch, ScriptedRun()) as page:
        repo = FileFormRepository(AppSettings().app_data_root)
        repo.save_answer(GENERAL, _SALARY, "90,000 CAD")
        repo.save_answer("Example Works (CA)", "are you legally authorized to work?", "Yes")

        assert _answers(page) == [
            {"scope": "Example Works (CA)", "label": "are you legally authorized to work?", "value": "Yes"},
            {"scope": GENERAL, "label": _SALARY, "value": "90,000 CAD"},
        ]
        change = {"scope": GENERAL, "label": _SALARY, "value": "95,000 CAD"}
        assert page.request("POST", "/api/answers", change)[0] == 200
        assert repo.answer(GENERAL, _SALARY) == "95,000 CAD"
        assert page.request("POST", "/api/answers", change | {"value": " "})[0] == 200
        assert [a["scope"] for a in _answers(page)] == ["Example Works (CA)"]
        assert page.request("POST", "/api/answers", change)[0] == 409  # only an answer that exists can change


_LINE = "Fill these in yourself in Chrome: Location (City), Start date."


class _Inner:
    async def fill(self, *args: Any, **kwargs: Any) -> FillStep:
        return FillStep("review", FormCursor("j", 0, (), "review", None), manual=("Location (City)", "Start date"))


def test_the_list_is_said_and_shown_on_the_handoff(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[RunEvent] = []
    owner = _auto._Owner(prompts=None, on_event=events.append, stop=threading.Event())  # type: ignore[arg-type]  # unused
    job = build_job("j", {"title": "Engineer", "company": "Example Corp", "description": "x", "terms": ["Python"]})
    steps = _auto._FormSteps(_Inner(), owner)
    asyncio.run(steps.fill(None, job, make_pair("j"), None, resume_path="r.pdf"))  # type: ignore[arg-type]  # fake
    assert _LINE in [event.text for event in events]

    async def seen(self: WebPrompts, data: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
        return data

    monkeypatch.setattr(WebPrompts, "_wait", seen)
    run = RunController()
    for event in events:
        run.on_event(event)
    card: Any = asyncio.run(run.prompts.handoff("j", lambda: False))
    assert card["complete"] == ["Location (City)", "Start date"]

    run.on_event(RunEvent("form", "Filling the next form.", job_key="k", company="Other"))
    card = asyncio.run(run.prompts.handoff("k", lambda: False))
    assert card["complete"] == []


def _suggested() -> Candidate:
    candidate = build_candidate(sample_forms_candidate())
    entry = WorkAuthorization(
        country_code="CA", authorized=True, requires_sponsorship=False, source="resume_default",
        confirmed_at=datetime.now(UTC),
    )  # fmt: skip
    profile = candidate.application_profile.model_copy(update={"work_authorizations": [entry]})
    return candidate.model_copy(update={"application_profile": profile})


def test_a_country_read_from_the_resume_is_offered_but_still_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    candidate = _suggested()
    review = SimpleNamespace(conflicts=[], ambiguities=[], gaps=[], warnings=[], notices=[])
    monkeypatch.setattr(_web_owner, "_state", lambda: (candidate, review))
    [row] = _web_owner.profile()["work_authorizations"]
    assert row == {"country": "CA", "authorized": "", "sponsorship": "unknown", "suggested": True}

    asked: list[bool] = []

    def form(service: Any, keys: Any, ask_auths: bool, expected_revision: int | None = None) -> int:
        asked.append(ask_auths)
        return 0

    monkeypatch.setattr(_intake, "_run_form", form)
    container: Any = SimpleNamespace(service=SimpleNamespace(get_active_state=lambda: (candidate, None)))
    _intake._run_interactive_gaps(container, candidate.revision)  # the terminal asks too
    assert asked == [True]
