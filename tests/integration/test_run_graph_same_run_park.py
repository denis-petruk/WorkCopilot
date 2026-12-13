"""FR2-N1: a second `parked` row of one run is stored as the newest, so the read rule sees the latest state."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from job_automation.benchmarks.forms import make_pair
from job_automation.infrastructure.storage.outcome_repo import SQLiteOutcomeStore, SQLiteSubmitLedger
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.jobs.application.pipeline import (
    FormOutcome,
    PipelinePorts,
    RunReport,
    TailoredPosting,
    posting_key,
    run_pipeline,
)
from job_automation.jobs.domain.models import Job
from job_automation.orchestration.run_edges import OutcomeRecord
from job_automation.resolve.application.service import ResolveService
from tests.support.pipeline_fakes import _Fakes, posting
from tests.support.run_graph_fakes import (
    VERSIONS,
    FakeOutcomes,
    FakeResolver,
    FakeSession,
    ScriptedHandler,
    ScriptedSteps,
    interactive_ports,
)

RUN = "run-same"


def _run(ports: PipelinePorts) -> RunReport:
    return asyncio.run(run_pipeline(ports, max_requests=3, backoff=0.0))


def _store(tmp_path: Path) -> tuple[SQLiteOutcomeStore, SQLiteSubmitLedger]:
    database = SQLiteDatabase(tmp_path / "application.db")
    database.apply_migrations()
    return SQLiteOutcomeStore(database, applied_identity=lambda key: False), SQLiteSubmitLedger(database)


class _ServiceResolver(FakeResolver):
    """The pending list comes from the real ResolveService (its A20 rule: an unconfirmed submit is close-only)."""

    def pending(self, parked: Any) -> list[Any]:
        service = ResolveService(
            forms=SimpleNamespace(),  # type: ignore[arg-type]
            repository=SimpleNamespace(),
            candidate=lambda: None,
            save_profile=lambda profile: None,
            port=SimpleNamespace(),
            outcomes=FakeOutcomes(),
        )
        return list(service.pending(parked))


class _ClickThenRaise(ScriptedSteps):
    async def submit(self, page: Any, cursor: Any) -> Any:
        self.clicks += 1
        raise OSError("page closed after the click")


def _ports(
    fakes: _Fakes,
    store: SQLiteOutcomeStore,
    ledger: SQLiteSubmitLedger,
    handler: ScriptedHandler,
    steps: ScriptedSteps,
    run_id: str = RUN,
) -> PipelinePorts:
    async def tailor(job: Job) -> TailoredPosting:  # the gate parks, then the owner approves in resolve
        fakes.tailored.append(job)
        files = {"resume.txt": "Synthetic résumé", "letter.txt": "Synthetic letter"}
        return TailoredPosting(files, ("INVENTED",), (), "parked", ("INVENTED",), 0, pair=make_pair(job.job_id))

    ports = interactive_ports(
        fakes, handler, steps, FakeSession(),
        outcomes=store, versions=lambda: VERSIONS, resolver=_ServiceResolver(), submit_ledger=ledger, run_id=run_id,
    )  # fmt: skip
    return replace(ports, tailor=tailor)


def _scenario(tmp_path: Path, steps: ScriptedSteps) -> tuple[SQLiteOutcomeStore, ScriptedHandler, ScriptedSteps]:
    store, ledger = _store(tmp_path)
    identity = posting_key(posting("good"))
    first = ScriptedHandler(resolve_select=[{"finish": [identity], "close": []}], doc_review=["approve"])
    _run(_ports(_Fakes([posting("good")]), store, ledger, first, steps))
    latest = store.latest()[identity]
    assert (latest.outcome, latest.reason) == ("parked", "SUBMIT_UNCONFIRMED")
    second = ScriptedHandler(resolve_select=[{"finish": [], "close": []}])
    next_steps = ScriptedSteps([])
    fresh = _Fakes([posting("good2")])  # a new posting reopens resolve
    _run(_ports(fresh, store, ledger, second, next_steps, "run-next"))
    return store, second, next_steps


def test_same_run_park_then_error_after_click_is_unconfirmed(tmp_path: Path) -> None:
    """(a) parked -> resolve -> the submit clicks, then raises: the next run lists it close-only, 1 click in all."""
    steps = _ClickThenRaise(["auto_submit"])
    _, second, next_steps = _scenario(tmp_path, steps)
    listed = {item["job_key"]: item for item in second.payloads[0]["parked"]}
    entry = listed[posting_key(posting("good"))]
    assert entry["resumable"] is False and entry["reasons"] == ["SUBMIT_UNCONFIRMED"]
    assert steps.clicks == 1 and (next_steps.fills, next_steps.clicks) == ([], 0)


def test_same_run_park_then_unconfirmed_submit_is_kept(tmp_path: Path) -> None:
    """(b) the submit returns `unconfirmed` without an error after an earlier park: SUBMIT_UNCONFIRMED is kept."""
    steps = ScriptedSteps(["auto_submit"], submit_status="unconfirmed")
    store, second, next_steps = _scenario(tmp_path, steps)
    entry = {item["job_key"]: item for item in second.payloads[0]["parked"]}[posting_key(posting("good"))]
    assert entry["resumable"] is False and entry["reasons"] == ["SUBMIT_UNCONFIRMED"]
    assert steps.clicks == 1 and next_steps.clicks == 0


def test_same_run_park_then_retry_limit_is_kept(tmp_path: Path) -> None:
    """(c) RETRY_LIMIT after an earlier park of the same run is the latest state."""
    store, _ = _store(tmp_path)
    key = posting_key(posting("good"))
    store.record(RUN, key, OutcomeRecord("parked", "DOCS:INVENTED", None, None, (), None))
    for _ in range(3):
        store.record(RUN, key, OutcomeRecord("failed", "OSError", None, None, (), None))
    fakes = _Fakes([posting("good")])

    async def form(job: Job, key: str) -> FormOutcome:
        raise OSError("socket closed")

    _run(replace(fakes.ports(), outcomes=store, versions=lambda: VERSIONS, run_id=RUN, form=form))
    latest = store.latest()[key]
    assert (latest.outcome, latest.reason) == ("parked", "RETRY_LIMIT")
