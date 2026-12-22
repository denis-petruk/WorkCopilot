"""Each question the run asks reaches the page and each answer reaches the run."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from job_automation.entrypoints._prompts import OwnerPrompts, RunEvent
from job_automation.entrypoints._web_run import RunController, WebPrompts
from job_automation.jobs.ports import ReviewCancelled
from job_automation.tailoring.application.service import Decision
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
        "document": "Résumé", "text": "a number is not in your profile or the stored facts", "serious": False,
    }]  # fmt: skip
    status, headers, pdf = page.request("GET", f"/files/{review['id']}/resume.pdf")
    assert status == 200 and pdf.startswith(b"%PDF-") and headers["Content-Type"] == "application/pdf"
    assert page.request("GET", f"/files/{review['id']}/resume.pdf", token="")[0] == 401
    assert _answer(page, review, {"action": "submit"}) == 409  # not understood: the question stays open
    assert _answer(page, review, {"action": "revise", "kind": "letter", "feedback": "Shorter."}) == 200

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
        "review": Decision("revise", "letter", "Shorter."), "ask": "90000", "pause": True,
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
        with pytest.raises(ReviewCancelled):
            await prompts.review(pair())
        assert await prompts.pause("CAPTCHA") is False
        assert await prompts.ask({"label": "x"}) == ""
        assert await prompts.select([]) == {"finish": [], "close": []}
        assert await prompts.handoff("j1", lambda: False) == "stop"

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
