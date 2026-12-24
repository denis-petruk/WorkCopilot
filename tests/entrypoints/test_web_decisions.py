"""The two stops of an application on the page, what the status line says afterwards, and Stop at any time."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any, cast

import pytest

from job_automation.entrypoints._search import Ending
from job_automation.entrypoints._web_run import RunController, WebPerson
from job_automation.forms.application.service import ASSUMED, CAPTCHA, LEFT
from job_automation.jobs.domain.models import Job
from job_automation.orchestration.form_nodes import plain_reason
from tests.support.web_rig import HOSTILE, Page, ScriptedRun, began, documents, serving


@pytest.fixture
def run() -> ScriptedRun:
    return ScriptedRun()


@pytest.fixture
def page(monkeypatch: pytest.MonkeyPatch, run: ScriptedRun) -> Iterator[Page]:
    with serving(monkeypatch, run) as running:
        began(running)
        yield running


def _answer(page: Page, decision: dict[str, Any], answer: str) -> int:
    return page.request("POST", "/api/answer", {"id": decision["id"], "answer": answer})[0]


@pytest.mark.parametrize(("sent", "said"), [(1, "a job"), (4, "4 jobs")])
def test_a_company_that_already_got_an_application_is_named(
    monkeypatch: pytest.MonkeyPatch, sent: int, said: str
) -> None:
    run = ScriptedRun()
    run.sent_here = sent
    with serving(monkeypatch, run) as page:
        began(page)
        review = page.decision("review")
        assert review["notes"][0] == f"You have already applied to {said} at Example Robotics."
        assert _answer(page, review, "skip") == 200


def test_both_stops_round_trip(page: Page, run: ScriptedRun) -> None:
    review = page.decision("review")
    assert (review["company"], review["title"]) == ("Example Robotics", HOSTILE)
    assert review["notes"] == ["Something about your work was left out because it couldn’t be checked."]
    status, headers, pdf = page.request("GET", f"/files/{review['id']}/resume.pdf")
    assert status == 200 and pdf == documents().files["resume.pdf"] and headers["Content-Type"] == "application/pdf"
    assert page.request("GET", f"/files/{review['id']}/resume.pdf", token="")[0] == 401
    assert page.request("GET", f"/files/{review['id']}/resume.txt")[0] == 404
    assert _answer(page, review, "submitted") == 409  # not an answer to this question: it stays open
    assert _answer(page, review, "approve") == 200
    handoff = page.decision("handoff")
    assert handoff["recheck"] == ["What salary do you expect?"]
    assert _answer(page, review, "approve") == 409  # a stale answer changes nothing
    assert _answer(page, handoff, "approve") == 409
    assert _answer(page, handoff, "not_submitted") == 200
    page.server.run.join(10)

    assert run.answers == [True, False]
    state = page.state()["run"]
    assert state["status"] == "finished" and state["message"] == "That’s all of them. No matching jobs left."
    assert HOSTILE in {event["title"] for event in state["events"]} and state["current"] is None  # sent as data


def test_the_handover_ends_by_itself_when_the_owner_has_submitted(page: Page, run: ScriptedRun) -> None:
    _answer(page, page.decision("review"), "approve")
    page.decision("handoff")
    run.clicked.set()
    page.server.run.join(10)
    assert run.answers == [True, True]
    assert page.state()["run"]["counts"] == {"postings": 2, "submitted": 1, "skipped": 1}


@pytest.mark.parametrize("stop_at", ["review", "handoff"])
def test_stop_works_at_both_stops_and_the_page_says_so(page: Page, run: ScriptedRun, stop_at: str) -> None:
    if stop_at == "handoff":
        _answer(page, page.decision("review"), "approve")
    page.decision(stop_at)
    page.post("/api/stop", {})
    page.server.run.join(10)
    state = page.state()
    assert run.stopped and state["decision"] is None
    assert state["run"]["status"] == "finished" and state["run"]["message"].startswith("Stopped.")


def _switched(page: Page, **on: bool) -> None:
    page.server.run.stop()
    page.server.run.join(10)
    page.post("/api/switches", {"skip_review": False, "auto_submit": False} | on)
    page.post("/api/begin", {"title": "", "location": ""})


def test_both_switches_start_off_and_take_only_yes_or_no(page: Page) -> None:
    off = {"skip_review": False, "auto_submit": False}
    assert page.state()["switches"] == off
    assert page.request("POST", "/api/switches", {"skip_review": "no", "auto_submit": True})[0] == 400
    assert page.request("POST", "/api/switches", {"auto_submit": True})[0] == 400
    assert page.state()["switches"] == off


def test_without_the_review_the_form_is_the_first_stop(page: Page, run: ScriptedRun) -> None:
    _switched(page, skip_review=True)
    page.decision("handoff")
    assert run.answers == [True] and run.auto_clicks == 0


def test_with_both_switched_a_job_goes_out_without_a_stop(page: Page, run: ScriptedRun) -> None:
    run.sent_here = 2  # also at a company that got one before
    run.recheck = ("Notice period → Two weeks",)  # an answer of the model does not stop it
    _switched(page, skip_review=True, auto_submit=True)
    page.server.run.join(10)
    assert run.answers == [True, True] and run.auto_clicks == 1 and run.windows == 0


@pytest.mark.parametrize(("item", "confirms", "clicks"), [
    (f"Why us?{LEFT}", True, 0), (f"Any non-compete? → No{ASSUMED}", True, 0), (CAPTCHA, True, 0),
    ("Notice period → Two weeks", False, 1),  # clicked once, and the site did not confirm it
])  # fmt: skip
def test_auto_submit_hands_over_what_it_must_not_decide(
    page: Page, run: ScriptedRun, item: str, confirms: bool, clicks: int
) -> None:
    run.recheck, run.confirms = (item,), confirms
    _switched(page, skip_review=True, auto_submit=True)
    why = "It may already be sent" if clicks else "Not sent for you"
    assert page.decision("handoff")["why"].startswith(why)
    assert run.auto_clicks == clicks and run.windows == 1


def _finished(work: Any, *, stop: bool = False) -> dict[str, Any]:
    controller = RunController()
    controller.start(work)
    if stop:
        controller.stop()
        controller.stop()  # pressing it twice changes nothing
    controller.join(5)
    assert not controller.active
    return controller.state()


def test_a_crash_is_reported_without_its_message() -> None:
    async def crash(*_: object) -> Ending:
        raise RuntimeError("secret detail about alex@example.test")

    state = _finished(crash)
    assert state["status"] == "failed" and "RuntimeError" in state["message"] and "alex" not in state["message"]


def test_stop_before_the_work_began_still_ends_it() -> None:
    done: list[str] = []

    async def work(*_: object) -> Ending:
        await asyncio.sleep(30)
        done.append("ran")
        return Ending("")

    state = _finished(work, stop=True)
    assert state["status"] == "finished" and state["message"].startswith("Stopped.") and not done


@pytest.mark.parametrize("reason", [
    "docs:letter_length", "docs:too_long", "docs:not_printable",
    "docs:PersistenceError", "form:ACCOUNT_REQUIRED", "form:CAPTCHA_BLOCKED", "form:FORM_STUCK", "form:PAGE_LIMIT",
    "form:browser_error", "OWNER_SKIPPED", "NOT_SUBMITTED", "REPEAT_APPLICATION",
])  # fmt: skip
def test_the_owner_reads_a_sentence_and_never_a_code(reason: str) -> None:
    said = plain_reason(reason)
    assert said.endswith(".") and "_" not in said and ":" not in said


def test_an_answer_does_not_wait_for_the_look_at_the_form() -> None:
    """Looking for a confirmation takes seconds on a real page; the owner's answer counts at once."""

    async def scenario() -> str:
        person, looking, given_up = WebPerson(), asyncio.Event(), asyncio.Event()

        async def look() -> bool:
            looking.set()
            try:
                await asyncio.sleep(60)
            finally:
                given_up.set()
            return False

        async def show() -> tuple[str, ...]:
            return ()

        job = SimpleNamespace(posting=SimpleNamespace(company="Example Robotics", title="Developer"))
        waiting = asyncio.create_task(person.hand_over(cast(Job, job), (), look, look, show))
        await looking.wait()
        decision = person.decision()
        assert decision is not None
        person.answer(decision["id"], "not_submitted")
        sent = await asyncio.wait_for(waiting, 5)
        assert given_up.is_set() and person.decision() is None
        return "sent" if sent else "not sent"

    assert asyncio.run(scenario()) == "not sent"
