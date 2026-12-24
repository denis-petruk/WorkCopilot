"""The whole search, offline: from the boards to the owner's own click, and what ends it."""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from typing import Any

import httpx
import pytest

from job_automation.candidate.domain.models import ApplicationProfile, Location
from job_automation.forms.application.service import CAPTCHA
from job_automation.forms.ports import PageError
from job_automation.infrastructure.locking.local_lock import exclusive
from job_automation.infrastructure.search.greenhouse import GreenhouseAdapter
from job_automation.infrastructure.storage.candidate_repo import SQLiteCandidateRepository
from job_automation.jobs.domain.models import Job
from job_automation.orchestration import posting_nodes
from job_automation.orchestration.run_context import NOT_REFILLED
from job_automation.orchestration.run_ports import Documents
from tests.support.run_rig import SENT, ClickedPage, run_rig
from tests.support.scripted_wire import reply

WROTE = "Why us? → I enjoy building reliable services."  # the model's answer, listed for the owner to check

_SALARY = '<label for="pay">What is your current salary?</label><input id="pay" type="text" required>'
_CERTIFY = '<label for="ok">I certify that this is true.</label><input id="ok" type="checkbox" required>'
_HUMAN = '<iframe src="https://www.google.com/recaptcha/api2/anchor"></iframe>'


def test_every_job_stops_twice_and_a_second_search_offers_none_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = run_rig(monkeypatch, tmp_path, jobs=2)
    limited = iter([None, None, httpx.Response(429)])  # one in the middle of the run
    rig.wire.fault = lambda schema, text: next(limited, None)

    ending = rig.run()

    assert ending.ok and ending.text.startswith("That’s all of them")
    assert rig.waits == [15.0]  # waited, then carried on
    assert len(rig.owner.approvals) == 2 and rig.owner.handovers == [(WROTE,), (WROTE,)]
    assert [row for row in rig.outcomes() if row[0] == "applied"] == [SENT] * 2
    assert {"searching", "posting", "documents", "form", "waiting", "submitted"} <= {e.kind for e in rig.events}
    assert not any(word in rig.said() for word in ("@", "Alex", "Mina", "555"))

    assert rig.run().ok
    assert len(rig.owner.approvals) == 2 and len(rig.pages) == 4  # each is filled, then shown


def test_the_form_is_filled_out_of_sight_and_then_opened_with_the_same_answers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig, kept = run_rig(monkeypatch, tmp_path), list[Path]()
    real = ClickedPage.upload

    async def upload(self: ClickedPage, field_id: str, path: str) -> None:
        kept.append(Path(path))
        await real(self, field_id, path)

    monkeypatch.setattr(ClickedPage, "upload", upload)
    assert rig.run().ok
    hidden, shown = rig.pages
    assert (hidden.visible, shown.visible) == (False, True)
    assert hidden.uploaded == shown.uploaded == [rig.owner.approvals[0].files["resume.pdf"]]
    assert sum("Why us?" in request for request in rig.wire.requests) == 1  # the model is asked once
    assert kept and not any(path.exists() or path.parents[1].exists() for path in kept)  # gone with the search


def test_a_window_that_cannot_be_filled_is_still_the_owners(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rig = run_rig(monkeypatch, tmp_path)
    real = ClickedPage.snapshot

    async def snapshot(self: ClickedPage) -> Any:
        if self.visible:
            raise PageError("browser_error", "snapshot")
        return await real(self)

    monkeypatch.setattr(ClickedPage, "snapshot", snapshot)
    rig.owner.click = rig.owner.says_sent = False
    assert rig.run().ok
    assert rig.owner.handovers == [(NOT_REFILLED,)] and rig.latest() == [("parked", "NOT_SUBMITTED")]


def test_what_only_the_owner_knows_is_listed_at_submit_and_never_asked_or_sent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = run_rig(monkeypatch, tmp_path, extra=_SALARY + _HUMAN)
    assert rig.run().ok
    left = "What is your current salary? → left for you, the app has no answer"
    assert rig.owner.handovers == [(WROTE, left, CAPTCHA)]
    assert "pay" not in rig.pages[0].values and rig.pages[0].values["fn"]
    assert not any("salary" in text for text in rig.wire.requests)


@pytest.mark.parametrize(("said", "listed"), [
    ("true", ("I certify that this is true. → ticked", WROTE)),
    ("", (WROTE, "I certify that this is true. → left for you, the app has no answer")),
])  # fmt: skip
def test_a_statement_the_model_agrees_to_is_the_first_thing_the_owner_reads(
    said: str, listed: tuple[str, ...], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = run_rig(monkeypatch, tmp_path, extra=_CERTIFY, ticks={"ok": said})
    assert rig.run().ok
    assert rig.owner.handovers == [listed] and rig.pages[0].values.get("ok", "") == said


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


def test_a_job_in_a_country_that_is_not_the_owners_is_skipped_before_anything_is_sent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = run_rig(monkeypatch, tmp_path)
    repo = SQLiteCandidateRepository(rig.db)
    assert (owner := repo.get_active_candidate()) is not None
    abroad = owner.personal_info.model_copy(update={"location": Location(country="United States")})
    none = ApplicationProfile()
    repo.save(owner.model_copy(update={"personal_info": abroad, "application_profile": none}))
    assert rig.run().ok
    assert rig.wire.requests == [] and rig.owner.approvals == []
    assert rig.latest() == [("skipped", "form:NOT_YOUR_COUNTRY")]


def test_a_job_the_owner_skips_is_not_offered_again(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rig = run_rig(monkeypatch, tmp_path)
    rig.owner.decisions = [False]
    assert rig.run().ok
    assert len(rig.owner.approvals) == 1 and rig.pages == []
    assert rig.latest() == [("skipped", "OWNER_SKIPPED")]
    assert rig.run().ok and len(rig.owner.approvals) == 1


def test_a_document_that_cannot_be_used_costs_one_job_and_the_run_goes_on(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = run_rig(monkeypatch, tmp_path, jobs=2)

    def bad(schema: str, text: str) -> httpx.Response | None:
        if schema != "_DraftDTO" or "Software Engineer 1" not in text:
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
    with exclusive(rig.settings.app_data_root / "run.lock") as ours:
        assert ours
        ending = rig.run()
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
        answered.set()

    try:
        asyncio.run(stopped())
    finally:
        answered.set()
    assert rig.outcomes() == [] and rig.owner.approvals == []  # nothing is held against the job
    rig.wire.fault = lambda schema, text: None
    assert rig.run().ok and rig.latest() == [SENT]


def test_every_model_call_is_traced_under_its_step_and_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rig = run_rig(monkeypatch, tmp_path)
    assert rig.run().ok
    models = [row for row in rig.traces() if str(row["event"]).startswith("call.")]
    assert {row["node"] for row in models} == {"match", "write", "fill"}
    assert len({row["run_id"] for row in models}) == 1 and all("Example Corp" not in str(row) for row in models)


def test_postings_are_read_eight_at_a_time_and_kept_in_order(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rig = run_rig(monkeypatch, tmp_path, jobs=9)
    lock, now, most, turn = threading.Lock(), [0], [0], threading.Barrier(8)

    def together(schema: str, text: str) -> httpx.Response | None:
        if schema != "JobModel":
            return None
        with lock:
            now[0] += 1
            most[0] = max(most[0], now[0])
            first = len([r for r in rig.wire.requests if "JobModel" in r]) <= 8
        if first:
            turn.wait(10)  # goes on only when eight are on their way
        with lock:
            now[0] -= 1
        # a job that asks for what the owner lacks is ruled out, whichever answer comes first
        return reply({"content": json.dumps({"required_skills": [{"name": "Team"}]})}) if "Team 2." in text else None

    rig.wire.fault = together
    rig.owner.decisions = [False] * 9
    assert rig.run().ok
    assert most[0] == 8
    asked = [e.title for e in rig.events if e.kind == "posting"]
    assert asked == [f"Software Engineer {n}" for n in (1, 3, 4, 5, 6, 7, 8, 9)]


def test_when_time_is_up_the_best_so_far_is_written_and_the_rest_is_read_later(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(posting_nodes, "READING_S", 0.0)
    rig, slow = run_rig(monkeypatch, tmp_path, jobs=3), threading.Event()

    def second_is_slow(schema: str, text: str) -> httpx.Response | None:
        if schema == "JobModel" and "Team 2." in text and not rig.owner.approvals:
            slow.wait(10)
        return None

    async def approve(job: Job, documents: Documents, sent_here: int) -> bool:
        rig.owner.approvals.append(documents)
        slow.set()
        return False

    rig.wire.fault = second_is_slow
    monkeypatch.setattr(rig.owner, "approve", approve)
    assert rig.run().ok
    asked = [e.title for e in rig.events if e.kind == "posting"]
    assert asked[0] != "Software Engineer 2" and sorted(asked) == [f"Software Engineer {n}" for n in (1, 2, 3)]


def test_time_never_ends_a_reading_that_found_nothing_yet(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(posting_nodes, "READING_S", 0.0)
    rig = run_rig(monkeypatch, tmp_path, jobs=10)
    lacks = reply({"content": json.dumps({"required_skills": [{"name": "Team"}]})})
    rig.wire.fault = lambda schema, text: lacks if schema == "JobModel" and "Team 10." not in text else None
    assert rig.run().ok
    assert [e.title for e in rig.events if e.kind == "posting"] == ["Software Engineer 10"]


def test_stop_and_an_outage_end_the_reading_of_every_posting(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rig = run_rig(monkeypatch, tmp_path, jobs=16)
    eight, answered = threading.Event(), threading.Event()

    def slow(schema: str, text: str) -> httpx.Response | None:
        if len(rig.wire.requests) >= 8:
            eight.set()
        answered.wait(20)
        return None

    rig.wire.fault = slow

    async def stopped() -> None:
        task = asyncio.create_task(rig.search())
        while not eight.is_set():
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 5)
        answered.set()

    try:
        asyncio.run(stopped())
        assert len(rig.wire.requests) == 8
    finally:
        answered.set()
    rig.wire.requests.clear()
    rig.wire.fault = lambda schema, text: httpx.Response(503, json={})
    assert not rig.run().ok
    # two rounds of eight postings, each tried once more: the other eight are never sent into the outage
    assert len(rig.wire.requests) <= 32 and rig.outcomes() == []


def test_a_search_that_runs_dry_asks_for_wider_titles(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rig, asked = run_rig(monkeypatch, tmp_path), list[str]()

    def ideas(schema: str, text: str) -> httpx.Response | None:
        if schema != "SearchIdea":
            return None
        asked.append(text)
        titles = [["Quantum Gardener"], ["Quantum Gardener", "Software Engineer"]][min(len(asked), 2) - 1]
        return reply({"content": json.dumps({"titles": titles, "level": "mid"})})

    rig.wire.fault = ideas
    assert rig.run(title="").ok
    assert len(rig.owner.approvals) == 1 and rig.outcomes()[-1][0] == "applied"
    assert len(asked) == 3 and "Already searched" not in asked[0]  # the third idea was nothing new, so it ended
    assert "Already searched: quantum gardener" in asked[1]
    assert "Looking for: software engineer." in rig.said()
    assert not any(secret in text for text in asked for secret in ("Example Corp", "@", "Alex"))


def test_without_an_idea_the_titles_come_from_the_resume(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rig = run_rig(monkeypatch, tmp_path)  # the model's answer to the plan is not one
    assert rig.run(title="").ok and "Looking for: backend developer, data analyst." in rig.said()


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
