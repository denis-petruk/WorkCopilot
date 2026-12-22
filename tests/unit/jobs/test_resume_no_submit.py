"""A no-submit run must stay non-submitting across checkpoints, even with final review off."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path

import pytest

from job_automation.entrypoints import app
from job_automation.entrypoints._run_driver import BrowserRunSession
from job_automation.forms.ports import PagePort
from job_automation.jobs.application.pipeline import TailoredPosting, resume_pipeline, run_pipeline
from job_automation.jobs.domain.models import Job
from job_automation.orchestration.run_edges import InterruptPayload, ResumeValue
from job_automation.orchestration.run_graph import open_sqlite_checkpointer
from tests.support.forms_rig import _KNOWN, _form, _Rig
from tests.support.html_page import HtmlPage
from tests.support.pipeline_fakes import _Fakes, posting
from tests.support.sample_data import make_pair


class _NoReservation:
    def reserve(self, idem_key: str, run_id: str, key: str) -> bool:
        raise AssertionError("A dry run must stop before reserving a submission")


@pytest.mark.parametrize("review", [True, False], ids=["final-review", "auto-submit"])
@pytest.mark.parametrize(
    ("saved", "repeat"), [(False, False), (True, False), (False, True)], ids=["new-flag", "saved-flag", "paused-again"]
)
def test_no_submit_on_either_side_of_resume(tmp_path: Path, review: bool, saved: bool, repeat: bool) -> None:
    io = _Fakes([posting("resume")])
    rig = _Rig(tmp_path)
    rig.gate.set_review(review)
    page = HtmlPage([_form(*_KNOWN, final=True)])

    @asynccontextmanager
    async def launch(key: str, url: str) -> AsyncIterator[PagePort]:
        yield page

    def read(key: str, name: str) -> bytes:
        value = io.files[key, name]
        return (value if isinstance(value, str) else json.dumps(value)).encode()

    async def tailor(job: Job) -> TailoredPosting:
        pair = make_pair(job.job_id)
        files = {"resume.txt": pair.resume.text, "letter.txt": pair.letter.text}
        return TailoredPosting(files, (), (), "passed", (), 0, pair=pair)

    def pause(payload: InterruptPayload) -> ResumeValue:
        assert payload["kind"] == "doc_review"
        raise KeyboardInterrupt

    def approve_docs(payload: InterruptPayload) -> ResumeValue:
        assert payload["kind"] == "doc_review", "A dry run must not ask for final submission"
        return "approve"

    handoffs: list[bool] = []

    def handoff() -> None:
        assert page.filled and page.clicks == 0
        handoffs.append(True)

    async def scenario() -> None:
        saver = open_sqlite_checkpointer(tmp_path / "checkpoint.db")
        session = BrowserRunSession(launch, asyncio.get_running_loop())
        ports = replace(
            io.ports(), read=read, tailor=tailor, stored_pair=make_pair, form_steps=rig.service,
            checkpointer=saver, interrupts=pause, no_submit=saved,
            submit_ledger=_NoReservation(), on_form_ready=handoff,
        )
        try:
            assert (await run_pipeline(ports, max_requests=1, backoff=0)).stopped == "paused"
            if repeat:
                # Interrupt again while switching to --no-submit. Even another resume must never relax it.
                restricted = replace(ports, no_submit=True)
                assert (await resume_pipeline(restricted, run_id=ports.run_id)).stopped == "paused"
            resumed = replace(ports, session=session, interrupts=approve_docs, no_submit=not saved and not repeat)
            report = await resume_pipeline(resumed, run_id=ports.run_id, max_requests=1)
            assert report.form_status == "cancelled" and report.form_reasons == ("NO_SUBMIT",)
            assert handoffs == [True] and not page.clicks
            assert "Stopped before Submit" in report.next_step
        finally:
            await session.aclose()
            saver.conn.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("argv", [["run", "--submit"], ["auto", "--submit"], ["final-review", "--set", "off"]])
def test_cli_cannot_enable_automatic_submission(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as refused:
        app.main(argv)
    assert refused.value.code == 2
