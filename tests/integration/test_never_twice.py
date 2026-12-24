"""An application that went out, or may have, is never offered again: whatever stopped the run, and under any id."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path
from typing import Any

import pytest

from job_automation.infrastructure.storage.outcome_repo import SQLiteOutcomeStore
from job_automation.orchestration import run_context
from job_automation.shared.errors import PersistenceError
from tests.support.run_rig import SENT, RunRig, run_rig

_UNSURE = ("parked", "SUBMIT_UNCONFIRMED")


def _again(rig: RunRig) -> None:
    """Search once more: the owner is neither shown the documents nor the form of anything handled before."""
    seen = len(rig.owner.approvals), len(rig.owner.handovers)
    assert rig.run().ok
    assert (len(rig.owner.approvals), len(rig.owner.handovers)) == seen


def _die(error: BaseException) -> None:
    raise error


def test_the_job_is_marked_before_the_owner_can_click(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rig = run_rig(monkeypatch, tmp_path)
    before: list[tuple[str, str | None]] = []
    rig.owner.at_submit = lambda: before.extend(rig.latest())
    assert rig.run().ok
    assert before == [_UNSURE] and rig.latest() == [SENT]


@pytest.mark.parametrize("fault", ["crash", "lost_write"])
def test_an_error_after_the_handover_never_offers_the_job_again(
    fault: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = run_rig(monkeypatch, tmp_path)
    if fault == "crash":
        rig.owner.at_submit = lambda: _die(RuntimeError("synthetic"))
        with pytest.raises(RuntimeError):
            rig.run()
    else:
        real = SQLiteOutcomeStore.record

        def record(self: SQLiteOutcomeStore, run_id: str, key: str, row: Any) -> None:
            if row.outcome == "applied":
                raise PersistenceError("outcomes:write_failed")
            real(self, run_id, key, row)

        monkeypatch.setattr(SQLiteOutcomeStore, "record", record)
        assert not rig.run().ok
        monkeypatch.setattr(SQLiteOutcomeStore, "record", real)
    assert rig.latest() == [_UNSURE]
    _again(rig)


@pytest.mark.parametrize("clicked", [True, False])
def test_stop_at_submit_keeps_what_the_page_shows(
    clicked: bool, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = run_rig(monkeypatch, tmp_path)

    def stopped() -> None:
        rig.pages[-1].clicked_by_owner = clicked
        _die(asyncio.CancelledError())

    rig.owner.at_submit = stopped
    with pytest.raises(asyncio.CancelledError):
        rig.run()
    assert rig.latest() == [SENT if clicked else _UNSURE]
    assert ("You sent it." if clicked else "won’t come up again") in rig.said()
    rig.owner.at_submit = lambda: None
    _again(rig)


def test_a_page_that_shows_the_form_went_outweighs_the_answer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = run_rig(monkeypatch, tmp_path)
    rig.owner.says_sent = False  # sent, but the owner says otherwise
    assert rig.run().ok and rig.latest() == [SENT]
    _again(rig)


def test_a_job_the_owner_did_not_send_is_closed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rig = run_rig(monkeypatch, tmp_path)
    rig.owner.says_sent = rig.owner.click = False
    assert rig.run().ok and rig.latest() == [("parked", "NOT_SUBMITTED")]
    _again(rig)


@pytest.mark.parametrize("outcome", [
    ("parked", "SUBMIT_UNCONFIRMED"), ("parked", "NOT_SUBMITTED"), ("parked", "MISSING:Why us?"),
    ("parked", None), ("applied", "OWNER_CONFIRMED"),
])  # fmt: skip
def test_what_an_older_version_left_at_submit_or_parked_never_comes_back(
    outcome: tuple[str, str | None], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = run_rig(monkeypatch, tmp_path)
    rig.owner.decisions = [False]
    assert rig.run().ok
    with rig.db.transaction() as conn:  # the row as an older version wrote it, without a version stamp or a print
        conn.execute("UPDATE posting_outcomes SET outcome = ?, reason = ?", outcome)
    _again(rig)


@pytest.mark.parametrize("change", ["new_id", "suffix_and_remote", "output_deleted"])
@pytest.mark.parametrize("sent", [True, False])
def test_a_repost_of_a_job_that_may_have_been_sent_is_skipped(
    change: str, sent: bool, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = run_rig(monkeypatch, tmp_path)
    if not sent:
        rig.owner.at_submit = lambda: _die(asyncio.CancelledError())
    try:
        rig.run()
    except asyncio.CancelledError:
        assert not sent
    rig.owner.at_submit = lambda: None
    rig.rows[0].update(id=9, absolute_url="https://job-boards.greenhouse.io/example/jobs/9")
    if change == "suffix_and_remote":
        rig.rows[0].update(company_name="Example Corp, Inc.", title="Software Engineer 1 (Remote)")
    elif change == "output_deleted":  # recognised from the database alone
        shutil.rmtree(rig.settings.app_data_root / "output")
    _again(rig)
    assert rig.latest()[-1] == ("skipped", "REPEAT_APPLICATION") and "already applied" in rig.said()


def test_each_approval_says_how_many_jobs_the_company_already_got(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = run_rig(monkeypatch, tmp_path, jobs=3)
    assert rig.run().ok
    assert rig.owner.sent_here == [0, 1, 2]


def test_the_same_job_listed_twice_is_applied_to_once(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rig = run_rig(monkeypatch, tmp_path, jobs=2)
    rig.rows[1].update(title=rig.rows[0]["title"], content=rig.rows[0]["content"])
    assert rig.run().ok
    assert len(rig.owner.handovers) == 1 and sorted(rig.latest()) == [SENT, ("skipped", "REPEAT_APPLICATION")]


@pytest.mark.parametrize("confirms", [True, False])
def test_auto_submit_clicks_once_and_believes_only_a_confirmation(
    confirms: bool, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(run_context, "CONFIRM_PAUSE_S", 0)
    rig = run_rig(monkeypatch, tmp_path)
    rig.owner.auto_submit = True
    rig.owner.at_submit = lambda: setattr(rig.pages[-1], "confirms", confirms)
    assert rig.run().ok
    assert rig.pages[-1].clicks == 1
    assert rig.latest() == [("applied", "AUTO_SUBMITTED") if confirms else ("parked", "NOT_SUBMITTED")]
    assert [e.text for e in rig.events if e.kind == "submitted"] == (["Sent for you."] if confirms else [])
    _again(rig)


def test_auto_submit_never_clicks_past_a_human_check(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(run_context, "detect_challenge", lambda snap: True)
    rig = run_rig(monkeypatch, tmp_path)
    rig.owner.auto_submit = True
    assert rig.run().ok and rig.pages[-1].clicks == 0
