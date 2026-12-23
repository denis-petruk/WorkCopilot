"""The run asks the owner during the run, leaves Submit to them and records what they did (synthetic data)."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal, cast

import pytest

from job_automation.forms.application.service import FillStep, FormCursor
from job_automation.forms.ports import PagePort
from job_automation.infrastructure.storage.outcome_repo import SQLiteOutcomeStore
from job_automation.infrastructure.tracing.trace_sink import JsonlTraceSink
from job_automation.jobs.application.pipeline import (
    PipelinePorts,
    TailoredPosting,
    posting_key,
    resume_pipeline,
    run_pipeline,
)
from job_automation.jobs.domain.models import Job, JobModel
from job_automation.jobs.ports import JobChunks, JobModelExtractor, ResolvePort
from job_automation.orchestration.run_context import ScratchSession
from job_automation.orchestration.run_edges import OutcomeRecord, QuestionItem
from job_automation.orchestration.run_graph import open_sqlite_checkpointer
from job_automation.shared.llm_trace import TracePublisher
from tests.support.pipeline_fakes import _Fakes, posting
from tests.support.sample_data import make_pair
from tests.unit.jobs.builders import database, tailored


class _Forms:
    """Parks a posting on one question until it is answered, then reaches the final page. Never submits."""

    def __init__(self, ask: bool) -> None:
        self.ask, self.answered, self.fills = ask, set[str](), 0

    async def fill(self, page: Any, job: Job, pair: Any, cursor: Any, **kwargs: Any) -> FillStep:
        self.fills += 1
        cur = FormCursor(job.job_id, 0, (0,), "review", None)
        if self.ask and job.job_id not in self.answered:
            return FillStep("parked", cur, ("MISSING:Why us?",))
        return FillStep("review", cur)


class _Resolver:
    def __init__(self) -> None:
        self.job_id = ""

    def pending(self, parked: Any) -> list[dict[str, Any]]:
        return [
            {"job_key": r.job_key, "employer": "Example", "reasons": [r.reason], "resumable": r.resumable}
            for r in parked
        ]

    def close(self, key: str) -> None:
        raise AssertionError("nothing is closed automatically")

    def hold(self, item: Any) -> None:
        self.job_id = item.job.job_id

    def questions(self, selected: Any) -> list[QuestionItem]:
        return [QuestionItem(id=selected[0], scope="Example", label="Why us?", choices=[])]


class _Session(ScratchSession):
    """The in-memory session plus placeholder pages: these fake forms never drive a browser."""

    def open_page(self, job_key: str, url: str) -> Any:
        return self.page(job_key) or self._pages.setdefault(job_key, cast(PagePort, object()))


def _ports(tmp_path: Path, names: list[str], *, ask: bool = False) -> tuple[PipelinePorts, _Forms]:
    fake, forms = _Fakes([posting(name) for name in names]), _Forms(ask)

    async def tailor(job: Job) -> TailoredPosting:
        return tailored(make_pair(job.job_id))

    ports = replace(
        fake.ports(), tailor=tailor, session=_Session(), form_steps=forms, record=None,
        outcomes=SQLiteOutcomeStore(database(tmp_path), lambda key: False), owner_submits=True, no_submit=True,
        run_max_postings=len(names),
    )
    return ports, forms


def _run(ports: PipelinePorts) -> Any:
    return asyncio.run(run_pipeline(ports, max_requests=3, backoff=0))


@pytest.mark.parametrize(
    ("answer", "outcome", "reason"),
    [("submitted", "applied", "OWNER_SUBMITTED"), ("not_submitted", "parked", "NOT_SUBMITTED"),
     ("skip", "skipped", "OWNER_SKIPPED")],
)  # fmt: skip
def test_what_the_owner_did_is_recorded(tmp_path: Path, answer: str, outcome: str, reason: str) -> None:
    ports, _ = _ports(tmp_path, ["a"])
    store = ports.outcomes
    assert store is not None
    seen_before_the_click: list[str | None] = []

    def handoff() -> str:
        assert answer != "skip", "no form for a skip"
        seen_before_the_click.extend(record.reason for record in store.latest().values())
        return answer

    review: Literal["approve", "skip"] = "skip" if answer == "skip" else "approve"
    _run(replace(ports, interrupts=lambda payload: review, on_form_ready=handoff))
    (record,) = store.latest().values()
    assert (record.outcome, record.reason) == (outcome, reason)
    # a crash during the click never re-offers it
    assert seen_before_the_click == ([] if answer == "skip" else ["SUBMIT_UNCONFIRMED"])


def test_a_captcha_nobody_passes_parks_the_posting(tmp_path: Path) -> None:
    ports, _ = _ports(tmp_path, ["a"])

    class Challenged:
        async def fill(self, page: Any, job: Job, pair: Any, cursor: Any, **kwargs: Any) -> FillStep:
            return FillStep("captcha", FormCursor(job.job_id, 0, (), "captcha", None))

    def nobody(payload: Any) -> Literal["approve", "timeout"]:
        return "approve" if payload["kind"] == "doc_review" else "timeout"

    report = _run(replace(ports, form_steps=Challenged(), interrupts=nobody))
    assert (report.form_status, report.form_reasons) == ("parked", ("CAPTCHA_TIMEOUT",))


@pytest.mark.parametrize(("elsewhere", "fills"), [("applied", 0), ("failed", 1)])
def test_a_posting_applied_by_something_else_meanwhile_is_skipped(tmp_path: Path, elsewhere: str, fills: int) -> None:
    ports, forms = _ports(tmp_path, ["a"])
    store = ports.outcomes
    assert store is not None
    handoffs: list[str] = []

    def review(payload: Any) -> Literal["approve"]:
        row = OutcomeRecord(elsewhere, None, None, None, (), None)
        store.record("another-run", posting_key(posting("a")), row)
        return "approve"

    def click() -> str:
        handoffs.append("owner")
        return "submitted"

    report = _run(replace(ports, interrupts=review, on_form_ready=click))
    assert report.error == "" and report.form_status == "applied"
    assert forms.fills == fills and len(handoffs) == fills


def test_twenty_parked_postings_are_asked_about_and_finished_without_graph_limit(tmp_path: Path) -> None:
    names = [f"p{n}" for n in range(20)]
    ports, forms = _ports(tmp_path, names, ask=True)
    resolver, clicks = _Resolver(), []

    def owner(payload: Any) -> Any:
        if payload["kind"] == "resolve_select":
            return {"finish": [entry["job_key"] for entry in payload["parked"]], "close": []}
        if payload["kind"] == "resolve_ask":
            forms.answered.add(resolver.job_id)
            return {"answered": [payload["questions"][0]["id"]]}
        return "approve"

    def click() -> str:
        clicks.append("owner")
        return "submitted"

    ports = replace(
        ports, resolver=cast(ResolvePort, resolver), interrupts=owner, on_form_ready=click,
    )
    report = _run(ports)
    assert report.error == "" and len(clicks) == 20
    assert ports.outcomes is not None
    assert {record.outcome for record in ports.outcomes.latest().values()} == {"applied"}


def test_resumed_report_keeps_the_postings_settled_before_the_pause(tmp_path: Path) -> None:
    ports, _ = _ports(tmp_path, ["a", "b"])
    saver = open_sqlite_checkpointer(tmp_path / "run-state.db")
    reviews: list[str] = []

    def owner(payload: Any) -> Literal["approve"]:
        reviews.append(payload["job_key"])
        if len(reviews) == 2:
            raise KeyboardInterrupt
        return "approve"

    files: dict[tuple[str, str], bytes] = {}
    stored: dict[str, Any] = {}

    def write(key: str, name: str, data: object) -> None:
        files[key, name] = data.encode() if isinstance(data, str) else json.dumps(data).encode()

    async def tailor(job: Job) -> TailoredPosting:
        stored[job.job_id] = make_pair(job.job_id)
        return tailored(stored[job.job_id])

    ports = replace(
        ports, checkpointer=saver, write=write, read=lambda key, name: files.get((key, name)), tailor=tailor,
        stored_pair=stored.get, interrupts=owner, on_form_ready=lambda: "submitted",
    )
    assert _run(ports).stopped == "paused"
    report = asyncio.run(resume_pipeline(replace(ports, interrupts=lambda payload: "approve"), run_id=None))
    assert [p.status for p in report.postings] == ["applied", "applied"]
    assert report.counts.applied == 2 and len({name.split("/")[0] for name in report.documents}) == 2
    saver.conn.close()


def test_extraction_trace_rows_carry_the_run_id(tmp_path: Path) -> None:
    ports, _ = _ports(tmp_path, ["a"])
    publisher = TracePublisher(JsonlTraceSink(tmp_path))

    async def extract(chunks: JobChunks) -> JobModel:
        with publisher.scope("job_search", "extract_job_requirements"):
            return JobModel(countries=("CA",))

    extractor = cast(JobModelExtractor, SimpleNamespace(extract=extract))
    _run(replace(ports, extractor=extractor, interrupts=lambda payload: "skip"))
    logs = [path.read_text() for path in (tmp_path / "traces").glob("*.jsonl")]
    rows = [json.loads(line) for log in logs for line in log.splitlines()]
    assert rows and all(row["run_id"] == "run-1" for row in rows)
