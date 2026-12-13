"""P4-F3: after a restart the driver shows and fills the documents of the posting being handled (S31-04, G4)."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from typing import Any

from job_automation.benchmarks.forms import make_pair
from job_automation.entrypoints import bootstrap
from job_automation.entrypoints._run_driver import BrowserRunSession, PairBox, TerminalInterruptHandler
from job_automation.jobs.application.pipeline import posting_key, resume_pipeline
from job_automation.jobs.ports import PostingScratch
from job_automation.shared.ids import stable_id
from job_automation.tailoring.application.service import Decision
from job_automation.tailoring.domain.documents import DocumentPair
from tests.integration.test_run_graph_resume import _paused_run, _ports
from tests.support.pipeline_fakes import _Fakes, posting
from tests.support.run_graph_fakes import FakeSession, ScriptedHandler, ScriptedSteps


async def _pause(reason: str) -> bool:
    return True


async def _final(rows: Any) -> Any:
    return "submit"


def test_restart_reviews_and_fills_the_rehydrated_posting(tmp_path: Path) -> None:  # P4-F3
    root = tmp_path / "app"
    fakes1, store = _paused_run(root, "doc_review", ["auto_submit"])
    fakes2, steps, session = _Fakes([posting("good")]), ScriptedSteps(["auto_submit"]), FakeSession()
    fakes2.files.update(fakes1.files)
    shown: list[DocumentPair] = []

    async def review(pair: DocumentPair) -> Decision:
        shown.append(pair)
        return Decision("approve")

    box = PairBox()
    handler = TerminalInterruptHandler(pause=_pause, final_review=_final, review=review, box=box, session=session)  # type: ignore[arg-type]
    saver = bootstrap.open_run_state(root)
    try:
        ports = replace(
            _ports(fakes2, ScriptedHandler(), steps, session, store, saver),
            interrupts=handler,
            on_posting=box.set_posting,
        )
        report = asyncio.run(resume_pipeline(ports, run_id="run-1"))
    finally:
        saver.conn.close()
    job_id = stable_id("pipeline-job", posting_key(posting("good")))
    assert [p.job_id for p in shown] == [job_id]  # the owner reviewed this posting's documents, not "cancel"
    assert box.job is not None and box.job.job_id == job_id
    assert (report.form_status, steps.clicks) == ("applied", 1)
    assert [job.job_id for job in fakes2.tailored] == []


def test_restart_refuses_a_stored_pair_of_another_run(tmp_path: Path) -> None:  # FR-F3
    root = tmp_path / "app"
    fakes1, store = _paused_run(root, "doc_review", ["auto_submit"])
    fakes2, steps, session = _Fakes([posting("good")]), ScriptedSteps(["auto_submit"]), FakeSession()
    fakes2.files.update(fakes1.files)
    shown: list[DocumentPair] = []

    async def review(pair: DocumentPair) -> Decision:
        shown.append(pair)
        return Decision("approve")

    def revised(job_id: str) -> DocumentPair:  # another run re-tailored the same job: the newest revision differs
        return make_pair(job_id)

    box = PairBox()
    handler = TerminalInterruptHandler(pause=_pause, final_review=_final, review=review, box=box, session=session)  # type: ignore[arg-type]
    saver = bootstrap.open_run_state(root)
    try:
        ports = replace(
            _ports(fakes2, ScriptedHandler(), steps, session, store, saver),
            interrupts=handler,
            on_posting=box.set_posting,
            stored_pair=revised,
        )
        report = asyncio.run(resume_pipeline(ports, run_id="run-1"))
    finally:
        saver.conn.close()
    assert shown == [] and box.pair is None  # nothing shown, nothing to fill
    assert (steps.fills, steps.clicks) == ([], 0) and report.stopped == "error" and "differs" in (report.error or "")
    seen = store.latest()[posting_key(posting("good"))]
    assert (seen.outcome, seen.reason) == ("failed", "artifact_mismatch")


def test_driver_fails_closed_when_the_box_holds_another_posting() -> None:  # P4-F3
    key, identity = "k-current", "identity-current"
    session = BrowserRunSession(launcher=lambda k, u: None)  # type: ignore[arg-type,return-value]
    scratch = PostingScratch(0, None, identity, "jd", None, None)  # type: ignore[arg-type]
    session.keep(key, scratch)
    box = PairBox()
    box.pair = make_pair("job-of-another-posting")
    box.job = type("J", (), {"job_id": "job-of-another-posting"})()
    reviewed: list[DocumentPair] = []

    async def review(pair: DocumentPair) -> Decision:
        reviewed.append(pair)
        return Decision("approve")

    handler = TerminalInterruptHandler(pause=_pause, final_review=_final, review=review, box=box, session=session)
    doc: Any = {"kind": "doc_review", "job_key": key, "employer": "E", "gate": "passed", "flags": [],
                "hints": [], "documents": [], "revisions_used": 0}
    final: Any = {"kind": "final_review", "job_key": key, "pages": 1, "unresolved_labels": [], "round": 0}
    assert handler(doc) == "cancel" and handler(final) == "cancel"
    assert reviewed == []
    box.job = type("J", (), {"job_id": stable_id("pipeline-job", identity)})()
    assert handler(doc) == "approve" and len(reviewed) == 1


def test_driver_fails_closed_when_the_posting_identity_is_unknown() -> None:  # P4-F3b
    key = "k-unknown"
    session = BrowserRunSession(launcher=lambda k, u: None)  # type: ignore[arg-type,return-value]
    box = PairBox()
    box.pair = make_pair("some-job")
    box.job = type("J", (), {"job_id": "some-job"})()  # the session holds no scratch for `key`: unconfirmable
    reviewed: list[DocumentPair] = []

    async def review(pair: DocumentPair) -> Decision:
        reviewed.append(pair)
        return Decision("approve")

    handler = TerminalInterruptHandler(pause=_pause, final_review=_final, review=review, box=box, session=session)
    doc: Any = {"kind": "doc_review", "job_key": key, "employer": "E", "gate": "passed", "flags": [],
                "hints": [], "documents": [], "revisions_used": 0}
    final: Any = {"kind": "final_review", "job_key": key, "pages": 1, "unresolved_labels": [], "round": 0}
    assert box.holds(session, key) is False
    assert handler(doc) == "cancel" and handler(final) == "cancel"
    assert reviewed == []
