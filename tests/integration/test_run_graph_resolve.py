"""S31-02/05: the resolve node (D21): parked listed, gate-parked approve reopens with recorded documents."""

from __future__ import annotations

import asyncio
import copy
import hashlib
from dataclasses import fields, replace
from pathlib import Path
from typing import Any

import pytest

from job_automation.benchmarks.forms import make_pair
from job_automation.entrypoints import bootstrap
from job_automation.entrypoints._run_driver import PairBox, TerminalInterruptHandler
from job_automation.entrypoints.config import AppSettings
from job_automation.jobs.application.pipeline import (
    PipelinePorts,
    RunReport,
    TailoredPosting,
    posting_key,
    run_pipeline,
)
from job_automation.jobs.domain.models import Job
from job_automation.orchestration import run_edges, run_graph
from job_automation.orchestration.run_edges import SeenRecord
from job_automation.shared.ids import stable_id
from job_automation.tailoring.application.service import Decision
from tests.support.pipeline_fakes import _Fakes, posting
from tests.support.run_graph_fakes import (
    VERSIONS,
    FakeOutcomes,
    FakeResolver,
    FakeSession,
    ScriptedHandler,
    ScriptedSteps,
    interactive_ports,
    synthetic_pair,
)


def _run(ports: PipelinePorts) -> RunReport:
    return asyncio.run(run_pipeline(ports, max_requests=3, backoff=0.0))


def _parking_tailor(fakes: _Fakes) -> Any:
    async def tailor(job: Job) -> TailoredPosting:
        fakes.tailored.append(job)
        files = {"resume.txt": "Synthetic résumé", "letter.txt": "Synthetic letter"}
        return TailoredPosting(files, ("INVENTED",), (), "parked", ("INVENTED",), 0, pair=make_pair(job.job_id))

    return tailor


def _ports(
    fakes: _Fakes, handler: ScriptedHandler, steps: ScriptedSteps, store: FakeOutcomes, resolver: FakeResolver
) -> PipelinePorts:
    ports = interactive_ports(
        fakes, handler, steps, FakeSession(), outcomes=store, versions=lambda: VERSIONS, resolver=resolver
    )
    return replace(ports, tailor=_parking_tailor(fakes))


def test_resolve_gate_parked_approve() -> None:
    """S31-05: a gate-parked posting selected in resolve is approved; the form opens with the recorded documents."""
    fakes, store, resolver = _Fakes([posting("good")]), FakeOutcomes(), FakeResolver()
    identity = posting_key(posting("good"))
    handler = ScriptedHandler(
        resolve_select=[{"finish": [identity], "close": []}], doc_review=["approve"]
    )
    steps = ScriptedSteps(["auto_submit"])
    report = _run(_ports(fakes, handler, steps, store, resolver))
    assert handler.kinds() == ["resolve_select", "doc_review"]
    shown = handler.payloads[1]["documents"]
    assert sorted(ref["kind"] for ref in shown) == ["letter", "resume"]
    assert len(fakes.tailored) == 1  # the writer is not called again
    assert (len(steps.fills), steps.clicks) == (1, 1)
    assert [(r.outcome, r.reason) for _, _, r in store.rows] == [("parked", "DOCS:INVENTED"), ("applied", None)]
    assert resolver.closed == [] and report.form_status == "applied"


def test_resolve_not_selected_is_closed_and_never_submitted() -> None:
    """S31-05 (D21): only an explicit close list closes (FR-F4); nothing is filled or clicked."""
    fakes, store, resolver = _Fakes([posting("good")]), FakeOutcomes(), FakeResolver()
    key = posting_key(posting("good"))
    handler = ScriptedHandler(resolve_select=[{"finish": [], "close": [key]}])
    steps = ScriptedSteps([])
    _run(_ports(fakes, handler, steps, store, resolver))
    assert resolver.closed == [key]
    assert (steps.fills, steps.clicks) == ([], 0)


def test_resolve_unselected_stay_parked() -> None:
    """FR-F4: select one of three, bare Enter (close []): the other two are not closed and stay parked."""
    fakes, store, resolver = _Fakes([posting("good")]), FakeOutcomes(), FakeResolver()
    for name in ("earlier-a", "earlier-b"):
        store.seen[name] = SeenRecord("parked", "NO_FORM", None, 0, ())
    identity = posting_key(posting("good"))
    handler = ScriptedHandler(resolve_select=[{"finish": [identity], "close": []}], doc_review=["approve"])
    _run(_ports(fakes, handler, ScriptedSteps(["auto_submit"]), store, resolver))
    assert resolver.closed == []
    assert {k for k, r in store.seen.items() if r.outcome == "parked"} == {"earlier-a", "earlier-b"}


def test_parked_listed_in_resolve_select() -> None:
    """S31-05: parked postings of this and earlier runs are listed; one without recorded documents is not resumable."""
    fakes, store, resolver = _Fakes([posting("good")]), FakeOutcomes(), FakeResolver()
    store.seen["earlier-run-key"] = SeenRecord("parked", "NO_FORM", None, 0, ())
    handler = ScriptedHandler(resolve_select=[{"finish": [], "close": []}])
    _run(_ports(fakes, handler, ScriptedSteps([]), store, resolver))
    listed = {item["job_key"]: item for item in handler.payloads[0]["parked"]}
    assert set(listed) == {"earlier-run-key", posting_key(posting("good"))}
    assert listed["earlier-run-key"]["resumable"] is False
    assert listed[posting_key(posting("good"))]["resumable"] is True
    assert listed[posting_key(posting("good"))]["reasons"] == ["DOCS:INVENTED"]


def test_resolve_form_parked_asks_missing_fact_then_refills() -> None:
    """S31-05 (D21): a form-parked posting reopens; a revealed missing fact is asked, then the form is refilled."""
    fakes, store, resolver = _Fakes([posting("good")]), FakeOutcomes(), FakeResolver()
    identity = posting_key(posting("good"))
    handler = ScriptedHandler(
        resolve_select=[{"finish": [identity], "close": []}], resolve_ask=[{"answered": ["x"]}], doc_review=["approve"]
    )
    steps = ScriptedSteps(["parked", "auto_submit"])
    _run(_ports(fakes, handler, steps, store, resolver))
    assert handler.kinds() == ["resolve_select", "doc_review", "resolve_ask"]
    assert handler.payloads[2]["questions"][0]["label"] == "Social security number"
    assert set(resolver.asked) == {("Social security number",)}  # a pure read: a node replay may repeat it
    assert (len(steps.fills), steps.clicks, len(fakes.tailored)) == (2, 1, 1)


def _state(**changes: Any) -> Any:
    return {**run_graph._initial_state("run-1"), **changes}


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"resolve_mode": "ask_current", "current": "k", "gate": "parked"}, "doc_review"),
        ({"resolve_mode": "ask_current", "current": "k", "gate": "passed"}, "form_fill"),
        ({"resolve_mode": "ask_current", "current": "k", "gate": "parked", "last_decision": "answered"}, "form_fill"),
        ({"resolve_mode": "ask_current", "current": None}, "report"),
        ({"resolve_mode": "done", "current": "k"}, "report"),
        ({"resolve_mode": "off", "current": "k"}, "report"),
        ({"resolve_mode": "select", "current": "k"}, "report"),
        ({"resolve_mode": "ask_current", "current": "k", "stopped": "error"}, "report"),
    ],
)
def test_route_after_resolve(changes: dict[str, Any], expected: str) -> None:
    state = _state(**changes)
    before = copy.deepcopy(state)
    assert run_edges.route_after_resolve(state) == expected
    assert state == before


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"resolve_mode": "select", "current": None}, "resolve"),
        ({"resolve_mode": "ask_current", "current": "k"}, "resolve"),
        ({"resolve_mode": "off", "current": "k", "ranked": ["k"], "tailored_count": 0}, "tailor"),
        ({"resolve_mode": "off", "current": None}, "report"),
        ({"resolve_mode": "select", "last_decision": "eof"}, "report"),
        ({"resolve_mode": "select", "stopped": "error"}, "report"),
    ],
)
def test_route_after_record(changes: dict[str, Any], expected: str) -> None:
    state = _state(**changes)
    before = copy.deepcopy(state)
    assert run_edges.route_after_record(state) == expected
    assert state == before


_EXTERNAL = (
    "query", "search", "seen", "record", "applied", "jd_page", "locate_jd", "chunk", "extractor", "evidence",
    "background", "profile", "ready", "cache", "prompt_version", "sleep",
)  # fmt: skip


class _Watch(ScriptedHandler):
    """Records how many form clicks had happened when each interrupt was raised."""

    def __init__(self, steps: ScriptedSteps, **answers: list[Any]) -> None:
        super().__init__(**answers)
        self.steps, self.clicks_at = steps, []  # type: ignore[var-annotated]

    def __call__(self, payload: Any) -> Any:
        self.clicks_at.append((payload["kind"], self.steps.clicks))
        return super().__call__(payload)


def _bootstrapped(
    settings: AppSettings, fakes: _Fakes, handler: ScriptedHandler, steps: ScriptedSteps, run_id: str | None = None
) -> PipelinePorts:
    """Ports as bootstrap builds them (real stores, real run folder); only the outside world is faked."""
    real = bootstrap.build_pipeline_ports(settings, title="Python Developer", location="CA", run_id=run_id)
    fake = fakes.ports()
    return replace(
        real,
        **{name: getattr(fake, name) for name in (f.name for f in fields(fake)) if name in _EXTERNAL},
        tailor=_parking_tailor(fakes),
        interrupts=handler,
        form_steps=steps,
        session=FakeSession(),
        stored_pair=synthetic_pair,
    )


def test_earlier_run_parked_posting_resumes_after_restart(tmp_path: Path) -> None:
    """P4-F5 (S31-05, D21): run 1 parks a posting; a fresh process resolves it from its stored run folder."""
    settings = AppSettings(app_data_root=tmp_path / "app")
    alpha, beta = posting("alpha"), posting("beta")
    identity = posting_key(alpha)
    key = hashlib.sha256(identity.encode()).hexdigest()[:12]

    fakes1, steps1 = _Fakes([alpha]), ScriptedSteps([])
    ports1 = _bootstrapped(settings, fakes1, ScriptedHandler(resolve_select=["eof"]), steps1)  # eof: nothing closed
    first_run = ports1.run_id
    _run(ports1)
    assert len(fakes1.tailored) == 1 and steps1.clicks == 0
    recorded = (tmp_path / "app" / "output" / first_run / key / "resume.txt").read_bytes()

    fakes2, steps2 = _Fakes([beta]), ScriptedSteps(["auto_submit"])  # a new process: nothing shared in memory
    handler = _Watch(
        steps2, resolve_select=[{"finish": [identity], "close": []}], doc_review=["approve"]
    )
    ports2 = _bootstrapped(settings, fakes2, handler, steps2)
    assert ports2.run_id != first_run
    report = _run(ports2)

    assert handler.kinds() == ["resolve_select", "doc_review"]
    listed = {item["job_key"]: item for item in handler.payloads[0]["parked"]}
    assert listed[identity]["resumable"] is True  # an earlier run's posting with recorded documents
    shown = {ref["kind"]: ref for ref in handler.payloads[1]["documents"]}
    assert handler.payloads[1]["job_key"] == key
    assert shown["resume"]["relpath"] == f"{key}/resume.txt"
    assert shown["resume"]["sha256"] == hashlib.sha256(recorded).hexdigest()
    assert [j.job_id for j in fakes2.tailored] == [stable_id("pipeline-job", posting_key(beta))]  # 0 writer calls
    assert handler.clicks_at == [("resolve_select", 0), ("doc_review", 0)]  # no click before the approval
    assert (len(steps2.fills), steps2.clicks) == (1, 1)
    assert steps2.submits == [stable_id("pipeline-job", identity)]  # the form was opened for that posting
    assert report.form_status == "applied"
    assert ports2.outcomes is not None and ports2.outcomes.latest()[identity].outcome == "applied"


class _PauseAt(ScriptedHandler):
    """Answers by script, but the owner presses Ctrl-C at the given payload kind."""

    def __init__(self, stop_at: str, **answers: list[Any]) -> None:
        super().__init__(**answers)
        self.stop_at = stop_at

    def __call__(self, payload: Any) -> Any:
        if payload["kind"] == self.stop_at:
            raise KeyboardInterrupt
        return super().__call__(payload)


def _restart_ports(settings: AppSettings, run_id: str, session: FakeSession, box: PairBox, shown: list[Any]) -> Any:
    """Ports rebuilt as bootstrap does after a restart, with the production terminal handler over a PairBox."""

    async def review(pair: Any) -> Decision:
        shown.append(pair)
        return Decision("approve")

    async def final(rows: Any) -> Any:
        return "submit"

    async def pause(reason: str) -> bool:
        return True

    handler = TerminalInterruptHandler(pause=pause, final_review=final, review=review, box=box, session=session)  # type: ignore[arg-type]
    ports = _bootstrapped(settings, _Fakes([]), ScriptedHandler(), ScriptedSteps(["auto_submit"]), run_id=run_id)
    return replace(ports, interrupts=handler, on_posting=box.set_posting, session=session)


def test_restart_while_resolving_an_earlier_parked_posting(tmp_path: Path) -> None:
    """FR-F1: Ctrl-C at the doc review of an earlier run's parked posting; a new process rebuilds it from its folder."""
    settings = AppSettings(app_data_root=tmp_path / "app")
    alpha, beta = posting("alpha"), posting("beta")
    identity = posting_key(alpha)
    key = hashlib.sha256(identity.encode()).hexdigest()[:12]
    ports1 = _bootstrapped(settings, _Fakes([alpha]), ScriptedHandler(resolve_select=["eof"]), ScriptedSteps([]))
    _run(ports1)
    handler2 = _PauseAt("doc_review", resolve_select=[{"finish": [identity], "close": []}])
    ports2 = _bootstrapped(settings, _Fakes([beta]), handler2, ScriptedSteps([]))
    assert _run(ports2).stopped == "paused"

    session, box, shown = FakeSession(), PairBox(), []  # type: ignore[var-annotated]
    ports3 = _restart_ports(settings, ports2.run_id, session, box, shown)
    assert isinstance(ports3.form_steps, ScriptedSteps)
    report = asyncio.run(run_pipeline_resume(ports3, ports2.run_id))
    assert [p.job_id for p in shown] == [stable_id("pipeline-job", identity)]  # reviewed, not "cancel"
    assert (len(ports3.form_steps.fills), ports3.form_steps.clicks) == (1, 1)
    assert report.form_status == "applied" and not report.error
    assert ports3.outcomes is not None and ports3.outcomes.latest()[identity].outcome == "applied"
    assert (tmp_path / "app" / "output" / ports1.run_id / key / "resume.txt").is_file()


def test_restart_resolving_earlier_posting_with_changed_document_ends_clean(tmp_path: Path) -> None:
    """FR-F1: the earlier run's document changed before the restart: failed/artifact_mismatch, --resume is clean."""
    settings = AppSettings(app_data_root=tmp_path / "app")
    alpha, beta = posting("alpha"), posting("beta")
    identity = posting_key(alpha)
    key = hashlib.sha256(identity.encode()).hexdigest()[:12]
    ports1 = _bootstrapped(settings, _Fakes([alpha]), ScriptedHandler(resolve_select=["eof"]), ScriptedSteps([]))
    _run(ports1)
    handler2 = _PauseAt("doc_review", resolve_select=[{"finish": [identity], "close": []}])
    ports2 = _bootstrapped(settings, _Fakes([beta]), handler2, ScriptedSteps([]))
    assert _run(ports2).stopped == "paused"
    (tmp_path / "app" / "output" / ports1.run_id / key / "resume.txt").write_bytes(b"tampered")

    session, box, shown = FakeSession(), PairBox(), []  # type: ignore[var-annotated]
    ports3 = _restart_ports(settings, ports2.run_id, session, box, shown)
    assert isinstance(ports3.form_steps, ScriptedSteps)
    report = asyncio.run(run_pipeline_resume(ports3, ports2.run_id))
    assert report.stopped == "error" and "differs" in (report.error or "")
    assert (shown, ports3.form_steps.fills, ports3.form_steps.clicks) == ([], [], 0)
    assert ports3.outcomes is not None
    latest = ports3.outcomes.latest()[identity]
    assert (latest.outcome, latest.reason) == ("failed", "artifact_mismatch")
    ports4 = _bootstrapped(settings, _Fakes([]), ScriptedHandler(), ScriptedSteps([]), run_id=ports2.run_id)
    again = asyncio.run(run_pipeline_resume(ports4, ports2.run_id))
    assert again.stopped == "no_postings" and again.error == "run:no_unfinished"  # the thread ended: a clean refusal


def test_earlier_run_documents_changed_fail_closed(tmp_path: Path) -> None:
    """P4-F5: a recorded document whose sha256 no longer matches is refused: no review, no fill, no click."""
    settings = AppSettings(app_data_root=tmp_path / "app")
    alpha, beta = posting("alpha"), posting("beta")
    identity = posting_key(alpha)
    key = hashlib.sha256(identity.encode()).hexdigest()[:12]
    fakes1 = _Fakes([alpha])
    ports1 = _bootstrapped(settings, fakes1, ScriptedHandler(resolve_select=["eof"]), ScriptedSteps([]))
    first_run = ports1.run_id
    _run(ports1)
    (tmp_path / "app" / "output" / first_run / key / "resume.txt").write_bytes(b"tampered")

    fakes2, steps2 = _Fakes([beta]), ScriptedSteps(["auto_submit"])
    handler = ScriptedHandler(resolve_select=[{"finish": [identity], "close": []}], doc_review=["approve"])
    report = _run(_bootstrapped(settings, fakes2, handler, steps2))
    assert handler.kinds() == ["resolve_select"]
    assert (steps2.fills, steps2.clicks) == ([], 0) and report.stopped == "error"
    assert "differs" in report.error


_RESUME_PDF = b"%PDF-1.4 synthetic resume"


class _PathSteps(ScriptedSteps):
    """Records the document paths handed to the form fill."""

    def __init__(self, script: list[str]) -> None:
        super().__init__(script)
        self.paths: list[tuple[str, str | None]] = []

    async def fill(
        self, page: Any, job: Any, pair: Any, cursor: Any, *, resume_path: str, letter_path: str | None = None,
        recheck: bool = False, resume_context: str | None = None,
    ) -> Any:  # fmt: skip
        self.paths.append((resume_path, letter_path))
        return await super().fill(
            page, job, pair, cursor, resume_path=resume_path, letter_path=letter_path, recheck=recheck,
            resume_context=resume_context,
        )


def _pdf_tailor(fakes: _Fakes, gate: str) -> Any:
    """A tailor with the four real files (text and PDF); `parked` leaves the posting for resolve."""

    async def tailor(job: Job) -> TailoredPosting:
        fakes.tailored.append(job)
        files: dict[str, str | bytes] = {
            "resume.txt": "Synthetic résumé", "letter.txt": "Synthetic letter",
            "resume.pdf": _RESUME_PDF, "letter.pdf": b"%PDF-1.4 synthetic letter",
        }  # fmt: skip
        flags = ("INVENTED",) if gate == "parked" else ()
        return TailoredPosting(files, flags, (), gate, flags, 0, pair=make_pair(job.job_id))  # type: ignore[arg-type]

    return tailor


def _pdf_ports(
    settings: AppSettings, fakes: _Fakes, handler: ScriptedHandler, steps: ScriptedSteps, gate: str,
    run_id: str | None = None,
) -> PipelinePorts:  # fmt: skip
    real = bootstrap.build_pipeline_ports(settings, title="Python Developer", location="CA", run_id=run_id)
    fake = fakes.ports()
    return replace(
        real,
        **{name: getattr(fake, name) for name in (f.name for f in fields(fake)) if name in _EXTERNAL},
        tailor=_pdf_tailor(fakes, gate),
        interrupts=handler,
        form_steps=steps,
        session=FakeSession(),
        stored_pair=synthetic_pair,
    )


def run_pipeline_resume(ports: PipelinePorts, run_id: str) -> Any:
    from job_automation.jobs.application.pipeline import resume_pipeline

    return resume_pipeline(ports, run_id=run_id)


def _assert_uploaded_pdf(path: str, settings: AppSettings, run_id: str) -> None:
    uploaded = Path(path)
    assert uploaded.is_absolute() and uploaded.suffix == ".pdf" and uploaded.exists()
    assert (settings.app_data_root / "output" / run_id) in uploaded.parents  # the folder holding the checked bytes
    assert hashlib.sha256(uploaded.read_bytes()).hexdigest() == hashlib.sha256(_RESUME_PDF).hexdigest()


def test_form_uploads_the_absolute_resume_pdf_of_the_same_run(tmp_path: Path) -> None:
    """P4b-F7: the form gets the absolute resume.pdf whose bytes match the recorded sha256."""
    settings = AppSettings(app_data_root=tmp_path / "app")
    steps = _PathSteps(["auto_submit"])
    ports = _pdf_ports(settings, _Fakes([posting("alpha")]), ScriptedHandler(doc_review=["approve"]), steps, "passed")
    report = _run(ports)
    assert report.form_status == "applied" and len(steps.paths) == 1
    _assert_uploaded_pdf(steps.paths[0][0], settings, ports.run_id)


def test_form_uploads_the_earlier_runs_resume_pdf_after_restart(tmp_path: Path) -> None:
    """P4b-F7: an earlier run's posting is uploaded from that run's folder, not the current one."""
    settings = AppSettings(app_data_root=tmp_path / "app")
    alpha = posting("alpha")
    identity = posting_key(alpha)
    ports1 = _pdf_ports(settings, _Fakes([alpha]), ScriptedHandler(resolve_select=["eof"]), ScriptedSteps([]), "parked")
    _run(ports1)
    steps2 = _PathSteps(["auto_submit"])
    handler = ScriptedHandler(resolve_select=[{"finish": [identity], "close": []}], doc_review=["approve"])
    ports2 = _pdf_ports(settings, _Fakes([posting("beta")]), handler, steps2, "parked")
    assert ports2.run_id != ports1.run_id
    report = _run(ports2)
    assert report.form_status == "applied" and len(steps2.paths) == 1
    _assert_uploaded_pdf(steps2.paths[0][0], settings, ports1.run_id)


class _Pause(ScriptedHandler):
    def __call__(self, payload: Any) -> Any:
        raise KeyboardInterrupt


def test_resume_sha_mismatch_fails_that_posting_once(tmp_path: Path) -> None:
    """P4b-F8: a changed document on --resume records the posting failed artifact_mismatch; the next resume is clean."""
    settings = AppSettings(app_data_root=tmp_path / "app")
    alpha = posting("alpha")
    identity = posting_key(alpha)
    key = hashlib.sha256(identity.encode()).hexdigest()[:12]
    ports1 = _pdf_ports(settings, _Fakes([alpha]), _Pause(), ScriptedSteps([]), "passed")
    assert _run(ports1).stopped == "paused"
    (tmp_path / "app" / "output" / ports1.run_id / key / "resume.txt").write_bytes(b"tampered")

    steps = _PathSteps(["auto_submit"])
    handler = ScriptedHandler(doc_review=["approve"])
    ports2 = _pdf_ports(settings, _Fakes([alpha]), handler, steps, "passed", ports1.run_id)
    report = asyncio.run(run_pipeline_resume(ports2, ports1.run_id))
    assert report.stopped == "error" and "differs" in (report.error or "")
    assert (steps.fills, steps.clicks) == ([], 0)
    assert ports2.outcomes is not None
    assert (ports2.outcomes.latest()[identity].outcome, ports2.outcomes.latest()[identity].reason) == (
        "failed", "artifact_mismatch",
    )  # fmt: skip
    ports3 = _pdf_ports(settings, _Fakes([alpha]), ScriptedHandler(), steps, "passed", ports1.run_id)
    again = asyncio.run(run_pipeline_resume(ports3, ports1.run_id))
    assert again.stopped == "no_postings"  # the thread was ended: it does not error again


def test_earlier_run_mismatch_fails_that_posting_and_continues(tmp_path: Path) -> None:
    """P4b-F8: one changed earlier posting is recorded failed artifact_mismatch; the next queued one still resolves."""
    settings = AppSettings(app_data_root=tmp_path / "app")
    alpha, beta = posting("alpha"), posting("beta")
    ids = [posting_key(alpha), posting_key(beta)]
    key = hashlib.sha256(ids[0].encode()).hexdigest()[:12]
    ports1 = _pdf_ports(
        settings, _Fakes([alpha, beta]), ScriptedHandler(resolve_select=["eof", "eof"]), ScriptedSteps([]), "parked"
    )
    _run(ports1)
    (tmp_path / "app" / "output" / ports1.run_id / key / "resume.txt").write_bytes(b"tampered")

    steps = _PathSteps(["auto_submit"])
    handler = ScriptedHandler(resolve_select=[{"finish": ids, "close": []}], doc_review=["approve"])
    ports2 = _pdf_ports(settings, _Fakes([posting("gamma")]), handler, steps, "parked")
    report = _run(ports2)
    assert ports2.outcomes is not None
    latest = ports2.outcomes.latest()
    assert (latest[ids[0]].outcome, latest[ids[0]].reason) == ("failed", "artifact_mismatch")
    assert latest[ids[1]].outcome == "applied" and steps.clicks == 1 and report.stopped != "error"
    assert ids[0] not in {r.job_key for r in ports2.outcomes.parked()}


def test_only_queued_mismatch_errors_then_resume_is_clean(tmp_path: Path) -> None:
    """S20 owner decision (review-4c A3): the only queued earlier posting mismatches -> the run errors after recording
    failed/artifact_mismatch; the next --resume of that run returns a clean no_postings."""
    settings = AppSettings(app_data_root=tmp_path / "app")
    alpha, beta = posting("alpha"), posting("beta")
    identity = posting_key(alpha)
    key = hashlib.sha256(identity.encode()).hexdigest()[:12]
    ports1 = _bootstrapped(settings, _Fakes([alpha]), ScriptedHandler(resolve_select=["eof"]), ScriptedSteps([]))
    _run(ports1)
    (tmp_path / "app" / "output" / ports1.run_id / key / "resume.txt").write_bytes(b"tampered")

    steps2 = ScriptedSteps(["auto_submit"])
    handler2 = ScriptedHandler(resolve_select=[{"finish": [identity], "close": []}], doc_review=["approve"])
    ports2 = _bootstrapped(settings, _Fakes([beta]), handler2, steps2)
    report2 = _run(ports2)
    assert report2.stopped == "error" and "differs" in (report2.error or "")
    assert ports2.outcomes is not None
    assert (ports2.outcomes.latest()[identity].outcome, ports2.outcomes.latest()[identity].reason) == (
        "failed", "artifact_mismatch",
    )  # fmt: skip
    assert (steps2.fills, steps2.clicks) == ([], 0)

    ports3 = _bootstrapped(settings, _Fakes([]), ScriptedHandler(), ScriptedSteps([]), run_id=ports2.run_id)
    again = asyncio.run(run_pipeline_resume(ports3, ports2.run_id))
    assert again.stopped == "no_postings" and not again.error
    assert (steps2.fills, steps2.clicks) == ([], 0)


def test_resume_reoffers_select_when_another_earlier_posting_is_parked(tmp_path: Path) -> None:
    """P5-F5: an earlier run's parked posting exists; --resume of a thread waiting at resolve_select re-offers it
    without an error and never deletes a thread that still has resumable work."""
    settings = AppSettings(app_data_root=tmp_path / "app")
    alpha, beta = posting("alpha"), posting("beta")
    identity = posting_key(alpha)
    ports1 = _bootstrapped(settings, _Fakes([alpha]), ScriptedHandler(resolve_select=["eof"]), ScriptedSteps([]))
    _run(ports1)  # alpha stays parked in an earlier run

    ports2 = _bootstrapped(settings, _Fakes([beta]), _Pause(), ScriptedSteps([]))
    assert _run(ports2).stopped == "paused"  # this run waits at resolve_select with alpha still resumable

    steps3 = ScriptedSteps([])
    handler3 = ScriptedHandler(resolve_select=["eof"])
    ports3 = _bootstrapped(settings, _Fakes([]), handler3, steps3, run_id=ports2.run_id)
    again = asyncio.run(run_pipeline_resume(ports3, ports2.run_id))
    assert not again.error and again.stopped != "error"
    assert handler3.kinds() == ["resolve_select"]
    assert identity in {item["job_key"] for item in handler3.payloads[0]["parked"]}
    assert steps3.clicks == 0
    assert ports3.outcomes is not None and identity in {r.job_key for r in ports3.outcomes.parked()}
