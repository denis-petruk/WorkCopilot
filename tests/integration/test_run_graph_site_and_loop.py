"""S35-01/02/04: form site per posting, the opt-in site filter, the ranked loop, loop_stop and --no-submit."""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import replace
from typing import Any

import pytest

from job_automation.entrypoints.bootstrap import MAX_RUN_POSTINGS
from job_automation.jobs.application.pipeline import (
    FormOutcome,
    PipelinePorts,
    RunReport,
    TailoredPosting,
    posting_key,
    run_pipeline,
)
from job_automation.jobs.domain.models import Job, ProviderPosting
from job_automation.shared.llm_trace import RUN_TRACE_KEYS, run_trace_fields
from tests.support.pipeline_fakes import FULL, _Fakes, posting
from tests.support.run_graph_fakes import (
    VERSIONS,
    FakeOutcomes,
    FakeSession,
    FakeSubmitLedger,
    ScriptedHandler,
    ScriptedSteps,
    interactive_ports,
)

GREENHOUSE = "https://boards.greenhouse.io/acme/jobs/1"
LEVER = "https://jobs.lever.co/acme/2"
INDEED = "https://www.indeed.com/viewjob?jk=3"
EMPLOYER = "https://careers.example.test/jobs/4"


def _post(name: str, url: str, description: str | None = FULL) -> ProviderPosting:
    return posting(name, description).model_copy(update={"apply_url": url})


def _run(ports: PipelinePorts) -> RunReport:
    return asyncio.run(run_pipeline(ports, max_requests=3, backoff=0.0))


def _ports(fakes: _Fakes, **overrides: Any) -> PipelinePorts:
    return replace(fakes.ports(), **overrides)


def _stored(fakes: _Fakes) -> PipelinePorts:
    return _ports(fakes, outcomes=FakeOutcomes(), versions=lambda: VERSIONS)


def _form_applied() -> Any:
    async def form(job: Job, key: str) -> FormOutcome:
        return FormOutcome("applied")

    return form


def _key(p: ProviderPosting) -> str:
    return hashlib.sha256(posting_key(p).encode()).hexdigest()[:12]


def test_run_report_shows_form_site_per_posting() -> None:  # S35-01 (happy)
    posts = [_post("a", GREENHOUSE), _post("b", LEVER), _post("c", INDEED), _post("d", EMPLOYER)]
    fakes = _Fakes(posts)
    report = _run(_ports(fakes))
    shown = {row.key: row.form_site for row in report.postings}
    assert shown == {
        _key(posts[0]): "greenhouse",
        _key(posts[1]): "lever",
        _key(posts[2]): "indeed",
        _key(posts[3]): "external:careers.example.test",
    }
    dumped = fakes.files[("", "report.json")]
    assert {row["key"]: row["form_site"] for row in dumped["postings"]} == shown
    assert dumped["counts"]["screened"] == 4 and dumped["loop_stop"] == "quota_met"


def test_site_filter_skips_before_any_call() -> None:  # S35-01 (happy)
    indeed, green = _post("ind", INDEED, description=None), _post("gh", GREENHOUSE)
    fakes = _Fakes([indeed, green])
    store = FakeOutcomes()
    report = _run(_ports(fakes, outcomes=store, versions=lambda: VERSIONS, form_sites=frozenset({"greenhouse"})))
    rows = {row.key: row for row in report.postings}
    assert rows[_key(indeed)].status == "site_filtered" and rows[_key(indeed)].reason is None
    assert fakes.urls == [] and len(fakes.extracted) == 1  # no JD fetch, no extract call for the filtered posting
    assert [j.posting.company for j in fakes.tailored] == ["Example gh"]
    assert {key for _, key, _ in store.rows} == {posting_key(green)}  # report-only: never a posting_outcomes row
    assert fakes.recorded == [] and report.counts.site_filtered == 1


def test_site_filter_unknown_kind_never_matches() -> None:  # S35-01 (failure): unparsable url is shown, then filtered
    odd = _post("odd", "")
    fakes = _Fakes([odd])
    report = _run(_ports(fakes, form_sites=frozenset({"greenhouse"})))
    assert [(r.status, r.form_site) for r in report.postings] == [("site_filtered", "unknown")]
    assert fakes.tailored == []


def test_trace_carries_site_kind_only() -> None:  # S35-01 (failure): no host, URL, label or value in trace keys
    seen: list[dict[str, Any]] = []
    fakes = _Fakes([_post("e", EMPLOYER)])

    async def tailor(job: Job) -> TailoredPosting:
        seen.append(dict(run_trace_fields()))
        return TailoredPosting({"resume.txt": "r", "letter.txt": "l"}, (), (), "passed", (), 0)

    _run(_ports(fakes, tailor=tailor))
    assert seen and seen[0]["node"] == "tailor" and seen[0]["form_site_kind"] == "external"
    assert all(isinstance(v, str | bool | int) for v in seen[0].values())
    assert "careers.example.test" not in json.dumps(seen) and "http" not in json.dumps(seen)
    token = RUN_TRACE_KEYS.set(
        {"form_site_kind": "external:evil.test", "host": "evil.test", "loop_stop": "cap_reached"}
    )
    try:
        assert run_trace_fields() == {}  # free text and keys no node emits drop
    finally:
        RUN_TRACE_KEYS.reset(token)


def test_apply_key_unchanged_by_form_site() -> None:  # S35-01 (happy): dedupe keys do not depend on the site filter
    posts = [_post("a", GREENHOUSE), _post("b", INDEED), _post("c", EMPLOYER)]
    plain = _run(_ports(_Fakes(list(posts))))
    filtered = _run(_ports(_Fakes(list(posts)), form_sites=frozenset({"greenhouse"})))
    assert {r.key for r in plain.postings} == {r.key for r in filtered.postings} == {_key(p) for p in posts}


def _gate_parking_first(fakes: _Fakes, writer_calls: list[str]) -> Any:
    async def tailor(job: Job) -> TailoredPosting:
        fakes.tailored.append(job)
        files = {"resume.txt": "Synthetic résumé", "letter.txt": "Synthetic letter"}
        writer_calls.append(job.posting.company)
        if len(fakes.tailored) == 1:
            writer_calls.append(job.posting.company)  # the one revision the gate allows
            return TailoredPosting(files, ("status_mismatch",), (), "parked", ("status_mismatch",), 1)
        return TailoredPosting(files, (), (), "passed", (), 0)

    return tailor


def test_gate_park_does_not_stop_loop() -> None:  # S35-02 (happy)
    fakes, writer = _Fakes([posting("p1"), posting("p2"), posting("p3")]), list[str]()
    store = FakeOutcomes()
    ports = replace(
        _stored(fakes),
        outcomes=store,
        run_max_postings=3,
        tailor=_gate_parking_first(fakes, writer),
        form=_form_applied(),
    )
    report = _run(ports)
    assert [(row.outcome, row.reason) for _, _, row in store.rows] == [
        ("parked", "DOCS:status_mismatch"),
        ("applied", None),
        ("applied", None),
    ]
    assert len(fakes.tailored) == 3 and len(writer) == 4  # 3 postings + 1 revision
    assert report.loop_stop == "quota_met"
    assert (report.counts.tailored, report.counts.parked, report.counts.applied) == (3, 1, 2)


def test_loop_stop_explains_low_tailor_count() -> None:  # S35-02 (happy)
    bad = [posting(f"x{i}", description=FULL + " match-fail") for i in range(9)]
    fakes = _Fakes([posting("good"), *bad])
    report = _run(replace(_stored(fakes), run_max_postings=3, form=_form_applied()))
    assert len(fakes.tailored) == 1
    assert report.loop_stop == "no_more_results"  # S41-01: the 10-posting page is not short, page 2 is empty
    others = [r for r in report.postings if r.status != "applied"]
    assert len(others) == 9 and all(r.reason is not None for r in others)  # every other row has an explicit reason
    assert (report.counts.screened, report.counts.eligible, report.counts.tailored) == (10, 1, 1)


@pytest.mark.parametrize("cap", [1, min(9, MAX_RUN_POSTINGS)])
def test_cap_still_bounds_writer_calls(cap: int) -> None:  # S35-02 (failure): the cap is not loosened
    fakes = _Fakes([posting(f"p{i}") for i in range(6)])
    report = _run(replace(_stored(fakes), run_max_postings=cap, form=_form_applied()))
    assert len(fakes.tailored) == cap
    assert [r.status for r in report.postings].count("outranked") == 6 - cap
    assert report.loop_stop == "quota_met"


def test_no_submit_cancels_before_reserve() -> None:  # S35-04 (failure guard): 0 reserve, 0 clicks, no persistence
    fakes, store, ledger = _Fakes([posting("good")]), FakeOutcomes(), FakeSubmitLedger()
    steps, session = ScriptedSteps(["review"]), FakeSession()
    handler = ScriptedHandler(doc_review=["approve"])  # a final_review prompt would raise: none is scripted
    ports = interactive_ports(
        fakes, handler, steps, session, outcomes=store, versions=lambda: VERSIONS, submit_ledger=ledger, no_submit=True
    )
    report = _run(ports)
    assert report.form_status == "cancelled" and report.form_reasons == ("NO_SUBMIT",)
    assert ledger.postings == set() and steps.clicks == 0 and store.rows == []
    assert [r.form_site_landed for r in report.postings] == ["external:jobs.example.test"]  # S35-04: apply key kept


def _landed(item: ProviderPosting) -> str:  # an unfiltered, no-submit run: the page the form step opened
    fakes = _Fakes([item])
    steps, session = ScriptedSteps(["review"]), FakeSession()
    ports = interactive_ports(
        fakes, ScriptedHandler(doc_review=["approve"]), steps, session,
        outcomes=FakeOutcomes(), versions=lambda: VERSIONS, submit_ledger=FakeSubmitLedger(), no_submit=True,
    )  # fmt: skip
    (row,) = _run(ports).postings
    return row.form_site_landed


def test_apply_page_follows_apply_url_for_unfiltered_postings() -> None:  # S35-04 (D18): no filter needed
    on_board = _post("board", "https://www.indeed.com/viewjob?jk=board")
    assert _landed(on_board) == "indeed"  # an apply_url on indeed.com still lands on indeed
    no_url = posting("nourl").model_copy(update={"apply_url": None})
    assert _landed(no_url) == "indeed"  # no apply_url: the board alias is opened
