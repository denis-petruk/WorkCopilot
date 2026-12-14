"""Precheck keeps the original park reason (FIX-R2-05, D8) and the report holds one entry per job key (D7)."""

from __future__ import annotations

from job_automation.jobs.application.pipeline import PostingOutcome, dedupe_postings, posting_key, precheck_route
from job_automation.jobs.domain.models import JobAlias, JobPostingFacts, JobSourceKey, ProviderPosting
from job_automation.orchestration.run_edges import SeenRecord, VersionStamp


def _posting() -> ProviderPosting:
    return ProviderPosting(
        alias=JobAlias(
            source=JobSourceKey(provider="indeed", provider_job_id="job-1"),
            url="https://www.indeed.com/viewjob?jk=job-1",
        ),
        facts=JobPostingFacts(title="Python Developer", company="Example 1", remote_country_codes=()),
        description="Synthetic description.",
        apply_url="https://jobs.example.test/1",
    )


def test_precheck_parked_keeps_original_reason() -> None:  # FIX-R2-05 happy (D8)
    from job_automation.jobs.application.pipeline import posting_key

    stamp = VersionStamp("e", "m", "c", "p")
    item = _posting()
    seen = {posting_key(item): SeenRecord("parked", "DOCS:status_mismatch", stamp, 0, ())}
    result = precheck_route(item, set(), seen, lambda _: False, stamp)
    assert result.route == "parked"
    assert result.original_reason == "DOCS:status_mismatch"


def test_report_two_batches_one_entry_per_job_key() -> None:  # FIX-R2-05 failure (owner 2026-12-14, D7)
    import asyncio

    from job_automation.jobs.application.pipeline import run_pipeline
    from tests.support.pipeline_fakes import _Fakes, posting

    repeated = posting("repeat")
    first_page = [repeated, *(posting(f"filler-{i}", description=None) for i in range(9))]
    fakes = _Fakes([*first_page, posting("repeat")])  # page 2 repeats the first key
    report = asyncio.run(run_pipeline(fakes.ports(), max_requests=2, backoff=0.0))
    keys = [item.key for item in report.postings]
    assert len(report.postings) >= 1
    assert len(keys) == len(set(keys))


def test_report_one_entry_per_job_key() -> None:  # FIX-R2-05 failure (D7)
    first = PostingOutcome(key="K", last_step="form", status="parked")
    other = PostingOutcome(key="J", last_step="form", status="applied")
    latest = PostingOutcome(key="K", last_step="form", status="applied")
    result = dedupe_postings((first, other, latest))
    assert [item.key for item in result] == ["K", "J"]  # one per key, first position kept
    assert result[0].status == "applied"  # the last outcome wins


def test_report_row_keeps_stored_park_reason() -> None:  # FIX-R2-05 happy (D8): black-box through run_pipeline
    import asyncio
    from dataclasses import replace

    from job_automation.jobs.application.pipeline import run_pipeline
    from tests.support.pipeline_fakes import _Fakes, posting
    from tests.support.run_graph_fakes import VERSIONS, FakeOutcomes

    item = posting("parked-before")
    store = FakeOutcomes({posting_key(item): SeenRecord("parked", "DOCS:status_mismatch", VERSIONS, 0, ())})
    fakes = _Fakes([item])
    ports = replace(fakes.ports(), outcomes=store, versions=lambda: VERSIONS)
    report = asyncio.run(run_pipeline(ports, max_requests=1, backoff=0.0))
    assert len(report.postings) == 1
    row = report.postings[0]
    assert (row.status, row.last_step) == ("parked", "precheck")
    assert row.original_reason == "DOCS:status_mismatch"


def test_later_duplicate_never_replaces_earlier_reason() -> None:  # FIX-R2-05, F9: amended D7
    first = PostingOutcome(key="K", last_step="jd", reason="hard_visa")
    other = PostingOutcome(key="J", last_step="form", status="applied")
    dup = PostingOutcome(key="K", last_step="precheck", reason="duplicate")
    result = dedupe_postings((first, other, dup))
    assert [item.key for item in result] == ["K", "J"]
    assert (result[0].last_step, result[0].reason) == ("jd", "hard_visa")
