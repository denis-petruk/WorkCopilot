"""Stops, errors and repeats after a form was handed over: nothing applied is lost or applied twice (synthetic)."""

from __future__ import annotations

import shutil
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from job_automation.entrypoints import _set_aside
from job_automation.entrypoints._prompts import HandoffResult
from job_automation.entrypoints._run_driver import PairBox, TerminalInterruptHandler
from job_automation.infrastructure.storage.outcome_repo import SQLiteOutcomeStore
from job_automation.orchestration.run_edges import ParkedItem
from job_automation.shared.errors import PersistenceError
from tests.integration.test_auto_run import _REF, _Rig, _rig

_APPLIED = ("applied", "OWNER_CONFIRMED")
_UNSURE = ("parked", "SUBMIT_UNCONFIRMED")


def _latest(rig: _Rig) -> list[tuple[str, str | None]]:
    store = SQLiteOutcomeStore(rig.db, applied_identity=lambda _: False)
    return [(seen.outcome, seen.reason) for seen in store.latest().values()]


def _answer(rig: _Rig, word: str) -> None:
    """The owner answers the yes/no questions about earlier applications with ``word``."""

    async def ask(question: Any) -> str:
        rig.owner.questions.append(question["label"])
        return word

    rig.owner.ask = ask  # type: ignore[method-assign]


def _handoff_raises(rig: _Rig, error: BaseException) -> None:
    async def handoff(job_key: str, submitted: Callable[[], bool]) -> HandoffResult:
        rig.owner.handoffs += 1
        raise error

    rig.owner.handoff = handoff  # type: ignore[method-assign]


@pytest.mark.parametrize("fault", ["stray_byte", "lost_write"])
def test_an_error_after_the_handover_never_offers_the_job_again(
    fault: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = _rig(monkeypatch, tmp_path, jobs=1)
    if fault == "stray_byte":
        _handoff_raises(rig, UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"))
    else:
        real = SQLiteOutcomeStore.record

        def record(self: SQLiteOutcomeStore, run_id: str, key: str, row: Any) -> None:
            if row.outcome == "applied":
                monkeypatch.setattr(SQLiteOutcomeStore, "record", real)
                raise PersistenceError("outcomes:write_failed")
            real(self, run_id, key, row)

        monkeypatch.setattr(SQLiteOutcomeStore, "record", record)
    rig.run()  # the question about it is left unanswered

    assert _latest(rig) == [_UNSURE]
    assert rig.owner.handoffs == 1 and len(rig.owner.reviews) == 1


@pytest.mark.parametrize("answer", ["not_submitted", "stop"])
def test_a_page_that_shows_the_form_went_outweighs_the_answer(
    answer: HandoffResult, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = _rig(monkeypatch, tmp_path, jobs=1)

    async def handoff(job_key: str, submitted: Callable[[], bool]) -> HandoffResult:
        rig.owner.handoffs += 1
        rig.owner.page().clicked_by_owner = True  # sent, but the person does not say so
        return answer

    rig.owner.handoff = handoff  # type: ignore[method-assign]
    assert rig.run() == 0
    assert _latest(rig) == [("applied", "OWNER_SUBMITTED")]
    assert rig.run() == 0 and rig.owner.handoffs == 1  # never offered again


@pytest.mark.parametrize("word", ["yes", "no"])
def test_stop_at_the_handover_is_asked_about_next_time(
    word: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = _rig(monkeypatch, tmp_path, jobs=1)
    real = rig.owner.handoff
    _handoff_raises(rig, EOFError())  # the person stops the run instead of answering
    assert rig.run() == 0
    assert _latest(rig) == [_UNSURE]

    rig.owner.handoff = real  # type: ignore[method-assign]
    _answer(rig, word)
    assert rig.run() == 0
    assert rig.owner.questions[0].startswith("Did you send your application for Software Engineer 1 at Example Corp")
    if word == "yes":
        assert _latest(rig) == [_APPLIED] and rig.owner.handoffs == 1
    else:
        assert _latest(rig) == [("applied", "OWNER_SUBMITTED")] and rig.owner.handoffs == 2


def test_stop_at_a_captcha_offers_the_job_again(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rig = _rig(monkeypatch, tmp_path, jobs=1, captcha=True)
    stop = threading.Event()
    real = rig.owner.pause

    async def stopped(reason: str) -> bool:
        stop.set()  # the page's Stop button: the waiting prompt returns "not done"
        return False

    rig.owner.pause = stopped  # type: ignore[method-assign]
    assert rig.run(stop) == 0
    assert not any("CAPTCHA" in str(reason) for _, reason in _latest(rig))

    rig.owner.pause = real  # type: ignore[method-assign]
    assert rig.run() == 0
    assert rig.owner.handoffs == 1 and _latest(rig) == [("applied", "OWNER_SUBMITTED")]


@pytest.mark.parametrize(("word", "kept", "recorded"), [("yes", [], 1), ("no", ["k"], 0), ("", [], 0)])
def test_resolving_a_not_submitted_job_asks_first(word: str, kept: list[str], recorded: int) -> None:
    marked: list[str] = []

    async def select(parked: list[Any]) -> dict[str, list[str]]:
        return {"finish": ["k"], "close": []}

    async def ask(question: Any) -> str:
        return word

    async def nothing(*_: Any) -> Any:
        raise AssertionError("not used")

    handler = TerminalInterruptHandler(
        pause=nothing, review=nothing, box=PairBox(), session=None, select=select, ask=ask,
        mark_submitted=marked.append,
    )
    entry = ParkedItem(job_key="k", employer="Example Corp", reasons=["NOT_SUBMITTED"], resumable=True)
    decision: Any = handler({"kind": "resolve_select", "parked": [entry]})
    assert decision["finish"] == kept and len(marked) == recorded


@pytest.mark.parametrize(
    ("change", "word"),
    [("new_id", "no"), ("new_id", "yes"), ("suffix_and_remote", "no"), ("output_deleted", "no")],
)
def test_a_reposted_job_needs_an_explicit_choice(
    change: str, word: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = _rig(monkeypatch, tmp_path, jobs=1)
    assert rig.run() == 0
    rig.rows[0].update(id=9, absolute_url="https://job-boards.greenhouse.io/example/jobs/9")  # reposted
    if change == "suffix_and_remote":
        rig.rows[0].update(company_name="Example Corp, Inc.", title="Software Engineer 1 (Remote)")
    elif change == "output_deleted":  # recognised from the database alone
        shutil.rmtree(rig.settings.app_data_root / "output")
    _answer(rig, word)

    assert rig.run() == 0

    assert len(rig.owner.questions) == 1 and "already applied" in rig.owner.questions[0]
    assert len(rig.owner.reviews) == rig.owner.handoffs == (2 if word == "yes" else 1)


@pytest.mark.parametrize("word", ["no", "yes"])
def test_a_twin_reopened_after_a_question_is_checked_again_before_its_form(
    word: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = _rig(monkeypatch, tmp_path, jobs=2, extra=_REF)
    rig.rows[1].update(title=rig.rows[0]["title"], content=rig.rows[0]["content"])

    async def ask(question: Any) -> str:
        rig.owner.questions.append(question["label"])
        return word if "already applied" in question["label"] else "A synthetic friend"

    rig.owner.ask = ask  # type: ignore[method-assign]

    assert rig.run() == 0

    assert len(rig.owner.reviews) == 2  # neither was a repeat yet when its documents were reviewed
    assert sum("already applied" in label for label in rig.owner.questions) == 1
    assert rig.owner.handoffs == (2 if word == "yes" else 1)


def test_set_aside_jobs_are_listed_in_plain_words_and_can_be_reopened(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = _rig(monkeypatch, tmp_path, jobs=1)
    rig.owner.decision = "skip"
    assert rig.run() == 0

    (entry,) = _set_aside.set_aside(rig.settings)
    assert (entry.title, entry.company, entry.why) == ("Software Engineer 1", "Example Corp", "You skipped it.")
    assert entry.url.startswith("https://job-boards.greenhouse.io/") and not entry.ask_submitted

    _set_aside.act(rig.settings, entry.id, "again")
    assert _set_aside.set_aside(rig.settings) == []
    rig.owner.decision = "approve"
    assert rig.run() == 0 and rig.owner.handoffs == 1


def test_a_job_left_at_submit_can_be_marked_submitted_from_the_list(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = _rig(monkeypatch, tmp_path, jobs=1)
    _handoff_raises(rig, EOFError())
    assert rig.run() == 0

    (entry,) = _set_aside.set_aside(rig.settings)
    assert entry.ask_submitted and "not clear if you sent" in entry.why
    _set_aside.act(rig.settings, entry.id, "submitted")

    assert _set_aside.set_aside(rig.settings) == [] and _latest(rig) == [_APPLIED]
    with pytest.raises(KeyError):
        _set_aside.act(rig.settings, entry.id, "again")  # an applied job is never reopened
