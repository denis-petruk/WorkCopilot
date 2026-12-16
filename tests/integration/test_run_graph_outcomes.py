"""S31-05/06/07: outcomes recorded by the run graph, failed on error, next ranked after a park, skips re-evaluated."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from job_automation.infrastructure.storage.outcome_repo import SQLiteOutcomeStore
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.jobs.application.pipeline import (
    FormOutcome,
    PipelinePorts,
    RunReport,
    TailoredPosting,
    posting_key,
    resume_pipeline,
    run_pipeline,
)
from job_automation.jobs.domain.models import Job
from job_automation.orchestration.run_edges import GRAPH_VERSION, OutcomeRecord, SeenRecord
from tests.support.pipeline_fakes import _Fakes, posting
from tests.support.run_graph_fakes import (
    VERSIONS,
    FakeOutcomes,
    FakeSession,
    ScriptedHandler,
    ScriptedSteps,
    interactive_ports,
    stored_reader,
    synthetic_pair,
)


def _run(ports: PipelinePorts) -> RunReport:
    return asyncio.run(run_pipeline(ports, max_requests=3, backoff=0.0))


def _ports(fakes: _Fakes, store: FakeOutcomes, **overrides: Any) -> PipelinePorts:
    return replace(fakes.ports(), outcomes=store, versions=lambda: VERSIONS, **overrides)


def _form(outcomes: list[FormOutcome | Exception]) -> Any:
    async def form(job: Job, key: str) -> FormOutcome:
        item = outcomes.pop(0) if len(outcomes) > 1 else outcomes[0]
        if isinstance(item, Exception):
            raise item
        return item

    return form


def _parking_first(fakes: _Fakes) -> Any:
    async def tailor(job: Job) -> TailoredPosting:
        fakes.tailored.append(job)
        files = {"resume.txt": "Synthetic résumé", "letter.txt": "Synthetic letter"}
        if len(fakes.tailored) == 1:
            return TailoredPosting(files, ("INVENTED",), (), "parked", ("INVENTED",), 0)
        return TailoredPosting(files, (), (), "passed", (), 0)

    return tailor


def _outcomes(store: FakeOutcomes) -> list[tuple[str, str | None]]:
    return [(row.outcome, row.reason) for _, _, row in store.rows]


def test_form_error_keeps_outcomes() -> None:
    """S31-07: a form error keeps the skips, records the tailored posting failed and still reports the outranked."""
    fakes = _Fakes([posting("dead", description=None), posting("good"), posting("match")])
    store = FakeOutcomes()
    report = _run(_ports(fakes, store, form=_form([OSError("socket closed")])))
    assert (report.stopped, report.last_step) == ("error", "form")
    assert [p.status for p in report.postings] == ["skipped", "failed", "outranked"]
    assert report.postings[0].reason == "jd_unreachable" and report.postings[1].detail == "OSError"
    assert _outcomes(store) == [("skipped", "jd_unreachable"), ("failed", "OSError")]  # outranked not persisted
    failed = store.rows[1][2]
    assert store.rows[1][1] == posting_key(posting("good")) and failed.stamp == VERSIONS
    assert sorted(ref["kind"] for ref in failed.documents) == ["letter", "resume"]
    assert fakes.recorded == []  # the legacy record path is not used with an outcome store


def test_failed_retried_on_resume() -> None:
    """S31-07: resuming the same thread re-runs only the failing node: the writer is not called again."""
    fakes, store, calls = _Fakes([posting("good")]), FakeOutcomes(), []
    outcomes: list[FormOutcome | Exception] = [OSError("socket closed"), FormOutcome("applied")]

    async def form(job: Job, key: str) -> FormOutcome:
        calls.append(key)
        item = outcomes.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    ports = _ports(
        fakes, store, form=form, checkpointer=InMemorySaver(),
        read=stored_reader(fakes.files), stored_pair=synthetic_pair,
    )  # fmt: skip
    first = _run(ports)
    assert (first.stopped, first.postings[0].status) == ("error", "failed")  # D13: failed is recorded
    second = asyncio.run(resume_pipeline(ports, run_id="run-1"))
    assert second.postings[0].status == "applied"
    assert (len(fakes.tailored), len(calls)) == (1, 2)
    assert _outcomes(store) == [("failed", "OSError"), ("applied", None)]  # F1 (review-4): the D13 row, then applied


def test_failed_retry_cap() -> None:
    """S31-07: the fourth consecutive failure of a posting parks it RETRY_LIMIT instead of failing again."""
    fakes, store = _Fakes([posting("good")]), FakeOutcomes()
    seen: list[str] = []
    for number in range(1, 5):
        ports = _ports(fakes, store, run_id=f"run-{number}", form=_form([OSError("socket closed")]))
        report = _run(ports)
        seen.append(report.postings[0].status or "")
        assert report.stopped == "error"
    assert seen == ["failed", "failed", "failed", "parked"]
    assert _outcomes(store)[-1] == ("parked", "RETRY_LIMIT")
    assert len(fakes.tailored) == 4
    assert _run(_ports(fakes, store, run_id="run-5")).postings[0].status == "parked"  # now offered to resolve only
    assert len(fakes.tailored) == 4


def test_retry_cap_holds_across_resumes_of_one_run(tmp_path: Path) -> None:
    """FR-F5: failures of one run (run --resume) count separately from the deduped rows: the 4th parks RETRY_LIMIT."""
    database = SQLiteDatabase(tmp_path / "application.db")
    database.apply_migrations()
    store = SQLiteOutcomeStore(database, applied_identity=lambda key: False)
    fakes = _Fakes([posting("good")])
    ports = _ports(
        fakes, store, form=_form([OSError("socket closed")]), checkpointer=InMemorySaver(),  # type: ignore[arg-type]
        read=stored_reader(fakes.files), stored_pair=synthetic_pair,
    )  # fmt: skip
    seen = [_run(ports).postings[0].status]
    for _ in range(3):
        seen.append(asyncio.run(resume_pipeline(ports, run_id="run-1")).postings[0].status)
    assert seen == ["failed", "failed", "failed", "parked"]
    latest = store.latest()[posting_key(posting("good"))]
    assert (latest.outcome, latest.reason) == ("parked", "RETRY_LIMIT")
    assert len(fakes.tailored) == 1


def test_fake_outcomes_dedupe_like_sqlite() -> None:
    """FR-F5: the fake store drops a repeated (run, key, outcome) as the UNIQUE rule does, except counted failures."""
    store = FakeOutcomes()
    row = OutcomeRecord("parked", "A", None, None, (), None)
    store.record("run-1", "k", row)
    store.record("run-1", "k", OutcomeRecord("parked", "B", None, None, (), None))
    assert len(store.rows) == 1 and store.seen["k"].reason == "B"
    failed = OutcomeRecord("failed", "OSError", None, None, (), None)
    for _ in range(4):
        store.record("run-1", "k", failed)
    assert store.seen["k"].retries == 4


def test_after_park_next_ranked() -> None:
    """S31-05: a gate-parked posting does not end the run: the next ranked one is tailored up to the cap."""
    fakes, store = _Fakes([posting("good"), posting("good2"), posting("good3")]), FakeOutcomes()
    ports = _ports(fakes, store, run_max_postings=2, tailor=_parking_first(fakes), form=_form([FormOutcome("applied")]))
    report = _run(ports)
    assert [j.posting.company for j in fakes.tailored] == ["Example good", "Example good2"]
    assert _outcomes(store) == [("parked", "DOCS:INVENTED"), ("applied", None)]  # outranked is not persisted
    assert [p.status for p in report.postings] == ["parked", "applied", "outranked"]
    assert report.stopped == "after_form" and report.form_status == "applied"


def test_parked_next_run_reported_parked() -> None:
    """S31-05: a parked posting is reported parked (not applied) by the next run and is not tailored again."""
    fakes, store = _Fakes([posting("good")]), FakeOutcomes()
    _run(_ports(fakes, store, tailor=_parking_first(fakes)))
    second = _run(_ports(fakes, store, run_id="run-2"))
    assert [(p.status, p.reason) for p in second.postings] == [("parked", "DOCS:INVENTED")]
    assert second.counts.parked == 1
    assert len(fakes.tailored) == 1 and store.parked()[0].job_key == posting_key(posting("good"))


def _skipped(stamp: Any) -> FakeOutcomes:
    return FakeOutcomes({posting_key(posting("good")): SeenRecord("skipped", "skills_below_60", stamp, 0, ())})


def test_skip_reevaluated_after_version_change() -> None:
    """S31-06: a version-dependent skip recorded under other versions is scored again, stamped anew."""
    fakes, store = _Fakes([posting("good")]), _skipped(replace(VERSIONS, matcher="matcher-0"))
    report = _run(_ports(fakes, store))
    assert len(fakes.extracted) == 1  # the JD was read and the model ran again
    assert [p.status for p in report.postings] == ["parked"] and store.rows[0][2].stamp == VERSIONS


def test_skip_kept_same_versions() -> None:
    """S31-06: with the same versions the skip stays and the report shows its original reason, not `duplicate`."""
    fakes, store = _Fakes([posting("good")]), _skipped(VERSIONS)
    report = _run(_ports(fakes, store))
    assert fakes.extracted == [] and store.rows == []
    assert [(p.reason, p.status, p.original_reason) for p in report.postings] == [
        ("skills_below_60", "skipped", "skills_below_60")
    ]


def test_stale_thread_skips_applied_posting() -> None:
    """S31-05 (D28): the form step re-reads the store; a posting applied meanwhile is neither filled nor submitted."""
    fakes, session = _Fakes([posting("good")]), FakeSession()
    store = FakeOutcomes(applied_after=1, applied_key=posting_key(posting("good")))
    handler = ScriptedHandler(doc_review=["approve"])
    steps = ScriptedSteps([])
    report = _run(interactive_ports(fakes, handler, steps, session, outcomes=store, versions=lambda: VERSIONS))
    assert (steps.fills, steps.clicks, store.rows) == ([], 0, [])
    assert report.postings[0].status == "applied" and report.form_status == "applied"


def test_document_sha_mismatch_fails_artifact_mismatch() -> None:
    """S31-07: a document whose sha256 differs from its recorded ref is never uploaded: failed `artifact_mismatch`."""
    fakes, session, steps, saver = _Fakes([posting("good")]), FakeSession(), ScriptedSteps([]), InMemorySaver()

    def ports(handler: Any) -> PipelinePorts:
        return interactive_ports(
            fakes, handler, steps, session, outcomes=FakeOutcomes(), versions=lambda: VERSIONS, checkpointer=saver,
            read=stored_reader(fakes.files), stored_pair=synthetic_pair,
        )  # fmt: skip

    class Pause:
        def __call__(self, payload: Any) -> Any:
            raise KeyboardInterrupt

    assert _run(ports(Pause())).stopped == "paused"
    (key,) = {k for k, name in fakes.files if name == "resume.txt"}
    fakes.files[(key, "resume.txt")] = "Tampered résumé"  # the stored document no longer matches its recorded sha256
    report = asyncio.run(resume_pipeline(ports(ScriptedHandler(doc_review=["approve"])), run_id="run-1"))
    assert report.stopped == "error" and (report.error or "").startswith("ArtifactMismatch:") and steps.fills == []


def test_direct_graph_call_without_loop_fails_closed() -> None:
    """F1: a port called with no facade loop raises a typed error instead of spawning a private loop."""
    from job_automation.orchestration import run_graph

    _, run = run_graph._compile(_Fakes([posting("good")]).ports(), 1, 0.0, InMemorySaver())
    with pytest.raises(run_graph.NoRunLoop):
        run.call(lambda: asyncio.sleep(0))


def test_graph_version_bumped_for_outcomes() -> None:
    assert GRAPH_VERSION >= 3
