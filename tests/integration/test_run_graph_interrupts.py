"""S31-03: interrupt nodes and the driver loop of the run graph (CAPTCHA, doc review, final review, submit)."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from job_automation.infrastructure.storage.outcome_repo import SQLiteSubmitLedger
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.jobs.application.pipeline import RunReport, TailoredPosting, run_pipeline
from job_automation.orchestration import run_graph
from job_automation.orchestration.run_edges import InterruptPayload, ResumeValue
from tests.support.run_graph_fakes import (
    VERSIONS,
    FakeOutcomes,
    FakeSession,
    ScriptedHandler,
    ScriptedSteps,
    graph_fakes,
    interactive_ports,
)


def _run(ports: object) -> RunReport:
    return asyncio.run(run_pipeline(ports, max_requests=3, backoff=0.0))  # type: ignore[arg-type]


def test_captcha_interrupt_resume_same_page() -> None:
    """S31-03: the CAPTCHA pauses the graph; after `done` the same page object continues, nothing is refilled."""
    fakes, session = graph_fakes(), FakeSession()
    handler = ScriptedHandler(doc_review=["approve"], captcha=["done"], final_review=["submit"])
    steps = ScriptedSteps(["captcha", "review"])
    report = _run(interactive_ports(fakes, handler, steps, session))
    assert handler.kinds() == ["doc_review", "captcha", "final_review"]
    captcha = handler.payloads[1]
    assert captcha["kind"] == "captcha" and captcha["page_index"] == 0 and captcha["deadline"].endswith("Z")
    assert len(steps.fills) == 2 and steps.fills[0][0] is steps.fills[1][0]  # the same page object
    assert len(session.opened) == 1 and steps.fills[1][1] is not None and steps.fills[1][1].phase == "captcha"
    assert (report.stopped, report.form_status, steps.clicks) == ("after_form", "applied", 1)
    assert [r[1] for r in fakes.recorded] == ["tailored"]


def test_captcha_deadline_parks(monkeypatch: pytest.MonkeyPatch) -> None:
    """S31-03: a CAPTCHA that does not clear before the deadline parks the posting."""
    monkeypatch.setattr(run_graph, "CAPTCHA_SECONDS", -1)
    fakes, session = graph_fakes(), FakeSession()
    handler = ScriptedHandler(doc_review=["approve"], captcha=["done"])
    steps = ScriptedSteps(["captcha"])
    report = _run(interactive_ports(fakes, handler, steps, session))
    assert (report.form_status, report.form_reasons) == ("parked", ("CAPTCHA_TIMEOUT",))
    assert steps.clicks == 0 and len(steps.fills) == 1


def test_final_review_changes_rechecks() -> None:
    """S31-03: `changes` re-checks the current page once, shows the review again, then `submit` clicks."""
    fakes, session = graph_fakes(), FakeSession()
    handler = ScriptedHandler(doc_review=["approve"], final_review=["changes", "submit"])
    steps = ScriptedSteps(["review", "review"])
    report = _run(interactive_ports(fakes, handler, steps, session))
    assert [recheck for _, _, recheck in steps.fills] == [False, True]
    assert handler.kinds() == ["doc_review", "final_review", "final_review"]
    assert (report.form_status, steps.clicks) == ("applied", 1)


def test_final_review_submit_clicks_once() -> None:
    """S31-03: the same run id resumed with `submit` again is stopped by the ledger; one click in total."""
    ledger = _Ledger()
    steps = ScriptedSteps(["review", "review"])
    first = _run(
        interactive_ports(
            graph_fakes(),
            ScriptedHandler(doc_review=["approve"], final_review=["submit"]),
            steps,
            FakeSession(),
            submit_ledger=ledger,
        )
    )
    second = _run(
        interactive_ports(
            graph_fakes(),
            ScriptedHandler(doc_review=["approve"], final_review=["submit"]),
            steps,
            FakeSession(),
            submit_ledger=ledger,
        )
    )
    assert first.form_status == "applied"
    assert (second.form_status, second.form_reasons) == ("parked", ("SUBMIT_UNCONFIRMED",))
    assert steps.clicks == 1 and len(ledger.reserved) == 1


def test_fresh_run_after_unrecorded_reserve_never_clicks(tmp_path: Path) -> None:
    """P3-F5: a reserve left by run A without a record refuses run B for the same posting; 0 clicks, unconfirmed."""
    database = SQLiteDatabase(tmp_path / "application.db")
    database.apply_migrations()
    ledger = SQLiteSubmitLedger(database)
    steps_a, steps_b = ScriptedSteps(["review"]), ScriptedSteps(["review"])
    first = _run(  # run A: approved first submit clicks exactly once and leaves its reservation behind
        interactive_ports(
            graph_fakes(),
            ScriptedHandler(doc_review=["approve"], final_review=["submit"]),
            steps_a,
            FakeSession(),
            submit_ledger=ledger,
            run_id="run-A",
        )
    )
    assert (first.form_status, steps_a.clicks) == ("applied", 1)
    second = _run(
        interactive_ports(
            graph_fakes(),
            ScriptedHandler(doc_review=["approve"], final_review=["submit"]),
            steps_b,
            FakeSession(),
            submit_ledger=ledger,
            run_id="run-B",
        )
    )
    assert (second.form_status, second.form_reasons) == ("parked", ("SUBMIT_UNCONFIRMED",))
    assert steps_b.clicks == 0


def test_review_changes_limit_parks() -> None:
    """S31-03: the fourth `changes` parks REVIEW_LIMIT and nothing is clicked."""
    fakes, session = graph_fakes(), FakeSession()
    handler = ScriptedHandler(doc_review=["approve"], final_review=["changes"] * 4)
    steps = ScriptedSteps(["review"] * 4)
    report = _run(interactive_ports(fakes, handler, steps, session))
    assert (report.form_status, report.form_reasons) == ("parked", ("REVIEW_LIMIT",))
    assert steps.clicks == 0 and len(steps.fills) == 4


def test_doc_review_revise_one_call() -> None:
    """S31-03: `revise` makes exactly one revision call, shows the review again, then the form opens."""
    fakes, session = graph_fakes(), FakeSession()
    handler = ScriptedHandler(doc_review=["revise", "approve"], final_review=["submit"])
    steps = ScriptedSteps(["review"])
    revised: list[tuple[str, int]] = []

    async def revise(job: object, key: str) -> TailoredPosting:
        revised.append((key, len(session.opened)))  # no page is open while the documents are reviewed
        return TailoredPosting({"resume.txt": "Better résumé"}, (), (), "passed", (), 0)

    ports = replace(interactive_ports(fakes, handler, steps, session), revise=revise)
    report = _run(ports)
    assert [opened for _, opened in revised] == [0] and len(session.opened) == 1
    assert handler.kinds() == ["doc_review", "doc_review", "final_review"]
    assert [p["revisions_used"] for p in handler.payloads[:2]] == [0, 1]
    assert handler.payloads[1]["documents"][0]["revision"] == 2
    assert report.form_status == "applied" and report.model_calls == 3  # extract + tailor + exactly one revision


def test_doc_review_cancel_is_not_recorded() -> None:
    """S31-03 (D20): `cancel` at the document review opens no page, clicks nothing and records nothing."""
    fakes, session = graph_fakes(), FakeSession()
    handler = ScriptedHandler(doc_review=["cancel"])
    steps = ScriptedSteps([])
    report = _run(interactive_ports(fakes, handler, steps, session))
    assert (report.form_status, fakes.recorded, session.opened, steps.clicks) == ("cancelled", [], [], 0)


def test_ctrl_c_at_interrupt_reports_paused() -> None:
    """S31-03 (D9): Ctrl-C at an interrupt stops the run as paused with the resume command."""

    def handler(payload: InterruptPayload) -> ResumeValue:
        raise KeyboardInterrupt

    fakes, ledger = graph_fakes(), _Ledger()
    ports = replace(
        interactive_ports(fakes, ScriptedHandler(), ScriptedSteps([]), FakeSession(), submit_ledger=ledger),
        interrupts=handler,
    )
    report = _run(ports)
    assert report.stopped == "paused" and "run --resume run-1" in report.next_step
    assert fakes.recorded == []
    assert ledger.reserved == set()


def test_submit_node_refuses_a_non_submit_decision(monkeypatch: pytest.MonkeyPatch) -> None:
    """A1: even if the route wrongly sends a `cancel` to the submit node, 0 clicks and no ledger reservation."""
    monkeypatch.setattr(run_graph, "route_after_final_review", lambda state: "submit")
    ledger, steps = _Ledger(), ScriptedSteps(["review"])
    handler = ScriptedHandler(doc_review=["approve"], final_review=["cancel"])
    report = _run(interactive_ports(graph_fakes(), handler, steps, FakeSession(), submit_ledger=ledger))
    assert steps.clicks == 0 and ledger.reserved == set()
    assert report.form_status != "applied"


def test_real_ctrl_c_pauses_and_a_late_submit_never_clicks() -> None:
    """S31-03 (D9): a real SIGINT hits the main thread; the run is paused and a late "submit" is ignored."""
    import _thread  # noqa: PLC0415
    import time  # noqa: PLC0415

    answered: list[str] = []

    def handler(payload: InterruptPayload) -> ResumeValue:
        if payload["kind"] == "doc_review":
            return "approve"
        _thread.interrupt_main()
        time.sleep(0.6)  # the owner answers after the interrupt
        answered.append("submit")
        return "submit"

    fakes, session = graph_fakes(), FakeSession()
    steps = ScriptedSteps(["review"])
    ports = replace(interactive_ports(fakes, ScriptedHandler(), steps, session), interrupts=handler)
    report = _run(ports)
    time.sleep(1.0)  # let the late answer arrive
    assert answered == ["submit"]
    assert report.stopped == "paused" and "run --resume run-1" in report.next_step
    assert steps.clicks == 0 and fakes.recorded == []
    assert ("", "report.json") in fakes.files


class _ClickThenRaise(ScriptedSteps):
    async def submit(self, page: Any, cursor: Any) -> Any:
        self.clicks += 1
        raise OSError("page closed after the click")


def test_error_after_reserve_parks_submit_unconfirmed(tmp_path: Path) -> None:
    """FR-F6: an error after the reservation parks SUBMIT_UNCONFIRMED; no later run clicks it again."""
    database = SQLiteDatabase(tmp_path / "application.db")
    database.apply_migrations()
    ledger = SQLiteSubmitLedger(database)
    store = FakeOutcomes()
    steps = _ClickThenRaise(["review", "review"])
    for run_id in ("run-A", "run-B"):
        _run(
            interactive_ports(
                graph_fakes(),
                ScriptedHandler(doc_review=["approve"], final_review=["submit"]),
                steps,
                FakeSession(),
                outcomes=store,
                versions=lambda: VERSIONS,
                submit_ledger=ledger,
                run_id=run_id,
            )
        )
    assert steps.clicks <= 1
    assert {(r.outcome, r.reason) for _, _, r in store.rows} == {("parked", "SUBMIT_UNCONFIRMED")}
    assert [s.outcome for s in store.seen.values()] == ["parked"]


def test_graph_recursion_limit_maps_to_graph_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """FR-F7: GraphRecursionError ends the run as stopped=error, run:graph_limit, with a report."""
    monkeypatch.setattr(run_graph, "recursion_limit", lambda *_: 2)
    fakes = graph_fakes()
    handler, steps = ScriptedHandler(doc_review=["approve"]), ScriptedSteps(["review"])
    report = _run(interactive_ports(fakes, handler, steps, FakeSession()))
    assert (report.stopped, report.error) == ("error", "run:graph_limit")
    assert ("", "report.json") in fakes.files


class _Ledger:
    def __init__(self) -> None:
        self.reserved: set[str] = set()

    def reserve(self, idem_key: str, run_id: str, key: str) -> bool:
        if idem_key in self.reserved:
            return False
        self.reserved.add(idem_key)
        return True
