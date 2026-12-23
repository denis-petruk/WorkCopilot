"""The whole search, offline: from the boards to the owner's own click, and what ends it."""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from typing import Any

import httpx
import pytest

from job_automation.forms.application.service import CAPTCHA
from job_automation.infrastructure.locking.local_lock import AdvisoryLock
from job_automation.infrastructure.search.greenhouse import GreenhouseAdapter
from job_automation.orchestration.run_edges import MAX_REWRITES
from tests.support.run_rig import SENT, run_rig
from tests.support.scripted_wire import reply

WROTE = "Why us? → I enjoy building reliable services."  # the model's answer, listed for the owner to check

_SALARY = '<label for="pay">What is your current salary?</label><input id="pay" type="text" required>'
_CERTIFY = '<label for="ok">I certify that this is true.</label><input id="ok" type="checkbox" required>'
_HUMAN = '<iframe src="https://www.google.com/recaptcha/api2/anchor"></iframe>'
_US = {"country_code": "US", "authorized": True, "requires_sponsorship": False,
       "confirmed_at": "2026-01-01T00:00:00+00:00"}


def test_every_job_stops_twice_and_a_second_search_offers_none_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = run_rig(monkeypatch, tmp_path, jobs=2)
    limited = iter([None, None, httpx.Response(429, headers={"Retry-After": "7"})])  # one in the middle of the run
    rig.wire.fault = lambda schema, text: next(limited, None)

    ending = rig.run()

    assert ending.ok and ending.text.startswith("That’s all of them")
    assert rig.waits == [7.0]  # waited as told, then carried on
    assert len(rig.owner.approvals) == 2 and rig.owner.handovers == [(WROTE,), (WROTE,)]
    assert [row for row in rig.outcomes() if row[0] == "applied"] == [SENT] * 2
    assert {"searching", "posting", "documents", "form", "waiting", "submitted"} <= {e.kind for e in rig.events}
    assert not any(word in rig.said() for word in ("@", "Alex", "Mina", "555"))

    assert rig.run().ok
    assert len(rig.owner.approvals) == 2 and len(rig.pages) == 2


def test_what_was_approved_is_what_is_uploaded(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rig = run_rig(monkeypatch, tmp_path)

    def tampered() -> None:
        for path in (rig.settings.app_data_root / "output").rglob("resume.pdf"):
            path.write_bytes(b"%PDF- something else")

    real = rig.owner.approve

    async def approve(*args: Any, **kwargs: Any) -> Any:
        tampered()
        return await real(*args, **kwargs)

    monkeypatch.setattr(rig.owner, "approve", approve)
    assert rig.run().ok
    assert rig.pages[0].uploaded == [rig.owner.approvals[0].files["resume.pdf"]]


def test_what_only_the_owner_knows_is_listed_at_submit_and_never_asked_or_sent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = run_rig(monkeypatch, tmp_path, extra=_SALARY + _CERTIFY + _HUMAN)
    assert rig.run().ok
    asked = ("What is your current salary?", "I certify that this is true.", "The check that you are human")
    left = [q if q == CAPTCHA else f"{q} → left for you, your profile doesn’t say" for q in asked]
    assert rig.owner.handovers == [(WROTE, *left)]
    assert {"pay", "ok"}.isdisjoint(rig.pages[0].values) and rig.pages[0].values["fn"]
    assert not any("salary" in text or "certify" in text for text in rig.wire.requests)


@pytest.mark.parametrize(("page", "said"), [
    ('<div class="g-recaptcha"></div>', "checks for humans"),
    ('<form data-auth><input id="pw" type="password"></form>', "sign in first"),
])  # fmt: skip
def test_a_form_nobody_can_reach_costs_only_that_job(
    page: str, said: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = run_rig(monkeypatch, tmp_path, before=[page])
    assert rig.run().ok
    assert rig.owner.handovers == [] and rig.pages[0].filled == [] and said in rig.said()


def test_a_country_without_an_answer_is_skipped_before_anything_is_sent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = run_rig(monkeypatch, tmp_path, profile={"work_authorizations": [_US]})
    assert rig.run().ok
    assert rig.wire.requests == [] and rig.owner.approvals == []
    assert rig.latest() == [("skipped", "form:COUNTRY_NOT_ANSWERED")]


def test_the_owner_can_ask_for_a_rewrite_a_few_times_and_skip(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = run_rig(monkeypatch, tmp_path)
    rig.owner.decisions = ["rewrite_letter" for _ in range(MAX_REWRITES)]
    rig.owner.decisions.append("skip")
    assert rig.run().ok
    assert len(rig.owner.approvals) == MAX_REWRITES + 1 and rig.pages == []
    assert rig.latest() == [("skipped", "OWNER_SKIPPED")]
    assert rig.run().ok and len(rig.owner.approvals) == MAX_REWRITES + 1  # not offered again


def test_a_document_that_cannot_be_used_costs_one_job_and_the_run_goes_on(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = run_rig(monkeypatch, tmp_path, jobs=2)

    def bad(schema: str, text: str) -> httpx.Response | None:
        if schema != "_DraftDTO" or "Team 1" not in text:
            return None
        draft = rig.wire.answer(schema)
        draft["letter"] = "Too short."
        return reply({"content": json.dumps(draft)})

    rig.wire.fault = bad
    assert rig.run().ok
    assert len(rig.owner.approvals) == 1 and "stayed true to your résumé" in rig.said()
    assert sorted(status for status, _ in rig.latest()) == ["applied", "skipped"]


@pytest.mark.parametrize(
    ("code", "reason"), [("too_long", "wouldn’t fit on one page"), ("charset", "a character the PDF can’t show")]
)
def test_a_letter_that_cannot_be_printed_is_skipped_with_its_own_reason(
    code: str, reason: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = run_rig(monkeypatch, tmp_path)

    def refused(*_: object, **__: object) -> bytes:
        raise ValueError(f"run:pdf_failed:{code}")

    monkeypatch.setattr("job_automation.entrypoints.bootstrap.render_letter_pdf", refused)
    assert rig.run().ok
    assert rig.owner.approvals == [] and reason in rig.said()


@pytest.mark.parametrize("back", [True, False])
def test_an_outage_is_waited_out_once_and_costs_no_job(
    back: bool, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = run_rig(monkeypatch, tmp_path)
    rig.wire.fault = lambda schema, text: (
        None if back and "Trying again" in rig.said() else httpx.Response(503, json={})
    )
    ending = rig.run()
    assert ending.ok is back
    if back:
        assert rig.latest() == [SENT]
    else:
        assert rig.outcomes() == [] and "No job is lost" in ending.text


def test_todays_limit_ends_the_search_also_across_restarts(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rig = run_rig(monkeypatch, tmp_path, jobs=3, DAILY_APPLICATION_CAP="1")
    for _ in range(2):
        assert "1 sent today" in rig.run().text
    assert len(rig.owner.handovers) == 1


def test_postings_that_always_fail_end_the_search(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rig = run_rig(monkeypatch, tmp_path)
    rig.wire.fault = lambda schema, text: httpx.Response(400, json={})
    assert "Try again later" in rig.run().text and rig.owner.approvals == []


def test_only_one_search_runs_at_a_time(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rig = run_rig(monkeypatch, tmp_path)
    lease = AdvisoryLock(rig.settings.app_data_root / "run.lock").try_acquire()
    assert lease is not None
    ending = rig.run()
    lease.release()
    assert not ending.ok and "already running" in ending.text and rig.wire.requests == []
    assert rig.run().ok  # the lock went with it


def test_stop_during_a_model_call_ends_the_search_at_once(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rig = run_rig(monkeypatch, tmp_path)
    writing, answered = threading.Event(), threading.Event()

    def slow(schema: str, text: str) -> httpx.Response | None:
        if schema == "_DraftDTO":
            writing.set()
            answered.wait(20)
        return None

    rig.wire.fault = slow

    async def stopped() -> None:
        task = asyncio.create_task(rig.search())
        while not writing.is_set():
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 5)

    try:
        asyncio.run(stopped())
    finally:
        answered.set()
    assert rig.outcomes() == [] and rig.owner.approvals == []  # nothing is held against the job
    rig.wire.fault = lambda schema, text: None
    assert rig.run().ok and rig.latest() == [SENT]


def test_every_step_leaves_one_trace_line_of_codes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rig = run_rig(monkeypatch, tmp_path)
    assert rig.run().ok
    steps = [row for row in rig.traces() if row["event"] == "step"]
    ended = [(row["node"], row["outcome"]) for row in steps[:9]]
    assert ended == [
        ("search", "ok"), ("match", "ok"), ("write", "ok"), ("approve", "waiting_for_owner"), ("approve", "ok"),
        ("fill", "ok"), ("hand_over", "waiting_for_owner"), ("hand_over", "applied:OWNER_SUBMITTED"),
        ("record", "applied:OWNER_SUBMITTED"),
    ]  # fmt: skip
    assert len({row["run_id"] for row in steps[:9]}) == 1 and all(row["posting"] for row in steps[2:9])
    assert all(set(row) >= {"seconds"} and "Example Corp" not in str(row) for row in steps)
    models = [row for row in rig.traces() if str(row["event"]).startswith("call.")]
    assert models and all(row["run_id"] == steps[0]["run_id"] for row in models)


def test_a_failed_rewrite_keeps_what_the_owner_already_saw(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rig = run_rig(monkeypatch, tmp_path)
    rig.owner.decisions = ["rewrite_resume"]
    rig.wire.fault = lambda schema, text: reply({"content": "not json"}) if rig.owner.approvals else None
    assert rig.run().ok
    first, second = rig.owner.approvals
    assert first == second


def test_postings_are_read_three_at_a_time_and_kept_in_order(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rig = run_rig(monkeypatch, tmp_path, jobs=7)
    lock, now, most, turn = threading.Lock(), [0], [0], threading.Barrier(3)

    def together(schema: str, text: str) -> httpx.Response | None:
        if schema != "JobModelExtraction":
            return None
        with lock:
            now[0] += 1
            most[0] = max(most[0], now[0])
            first = len([r for r in rig.wire.requests if "JobModelExtraction" in r]) <= 3
        if first:
            turn.wait(10)  # goes on only when three are on their way
        with lock:
            now[0] -= 1
        # a job that asks for what the owner lacks is ruled out, whichever answer comes first
        return reply({"content": json.dumps({"required_skills": [{"name": "Cobol"}]})}) if "Team 2." in text else None

    rig.wire.fault = together
    rig.owner.decisions = ["skip"] * 7
    assert rig.run().ok
    assert most[0] == 3
    asked = [e.title for e in rig.events if e.kind == "posting"]
    assert asked == [f"Software Engineer {n}" for n in (1, 3, 4, 5, 6, 7)]


def test_stop_and_an_outage_end_the_reading_of_every_posting(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rig = run_rig(monkeypatch, tmp_path, jobs=9)
    three, answered = threading.Event(), threading.Event()

    def slow(schema: str, text: str) -> httpx.Response | None:
        if len(rig.wire.requests) >= 3:
            three.set()
        answered.wait(20)
        return None

    rig.wire.fault = slow

    async def stopped() -> None:
        task = asyncio.create_task(rig.search())
        while not three.is_set():
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 5)

    try:
        asyncio.run(stopped())
        assert len(rig.wire.requests) == 3
    finally:
        answered.set()
    rig.wire.requests.clear()
    rig.wire.fault = lambda schema, text: httpx.Response(503, json={})
    assert not rig.run().ok
    # two rounds of three postings, each tried once more: the other six are never sent into the outage
    assert len(rig.wire.requests) <= 12 and rig.outcomes() == []


def test_a_search_that_runs_dry_asks_for_wider_titles(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rig, asked = run_rig(monkeypatch, tmp_path), list[str]()

    def ideas(schema: str, text: str) -> httpx.Response | None:
        if schema != "SearchIdea":
            return None
        asked.append(text)
        titles = [["Quantum Gardener"], ["Quantum Gardener", "Software Engineer"]][min(len(asked), 2) - 1]
        return reply({"content": json.dumps({"titles": titles, "years_experience": 3, "level": "mid"})})

    rig.wire.fault = ideas
    assert rig.run(title="").ok
    assert len(rig.owner.approvals) == 1 and rig.outcomes()[-1][0] == "applied"
    assert len(asked) == 3 and "Already searched" not in asked[0]  # the third idea was nothing new, so it ended
    assert "Already searched: quantum gardener" in asked[1]
    assert "Looking for: software engineer. Up to mid level" in rig.said()
    assert not any(secret in text for text in asked for secret in ("Example Corp", "@", "Alex"))


def test_when_the_model_names_only_wrong_titles_the_resume_is_searched_too(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig, asked = run_rig(monkeypatch, tmp_path), list[str]()

    def ideas(schema: str, text: str) -> httpx.Response | None:
        if schema != "SearchIdea":
            return None
        asked.append(text)
        titles = {"titles": ["Quantum Gardener"], "years_experience": 3, "level": "mid"}
        return reply({"content": json.dumps(titles)})

    rig.wire.fault = ideas
    ending = rig.run(title="")
    assert ending.ok and ending.text.startswith("That’s all of them")  # looked once more, then stopped
    assert rig.said().count("Looking once more") == 1 and len(asked) == 2
    assert len(rig.owner.approvals) == 1 and rig.outcomes()[-1][0] == "applied"


def test_without_an_idea_the_titles_come_from_the_resume(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rig = run_rig(monkeypatch, tmp_path)  # the model's answer to the plan is not one
    assert rig.run(title="").ok and "Looking for:" not in rig.said()


def test_the_rounds_of_one_search_read_each_board_once(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    read = list[str]()
    real = GreenhouseAdapter._list

    async def counted(self: Any, client: Any, gate: Any, board: str) -> Any:
        read.append(board)
        return await real(self, client, gate, board)

    monkeypatch.setattr(GreenhouseAdapter, "_list", counted)
    rig = run_rig(monkeypatch, tmp_path)
    assert rig.run().ok
    assert read and len(read) == len(set(read))
