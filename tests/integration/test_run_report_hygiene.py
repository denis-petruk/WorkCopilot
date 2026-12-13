"""Run report counters and per-posting detail (S31-08, design P4)."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any, cast

from pydantic import BaseModel

from job_automation.jobs.application.pipeline import PipelinePorts, PrescreenProfile, TailoredPosting, run_pipeline
from job_automation.jobs.domain.models import Job, JobModel, ProviderPosting
from job_automation.jobs.ports import JobChunks
from job_automation.shared.llm import LLMPort
from job_automation.shared.llm_counting import CountingLLMPort
from tests.support.pipeline_fakes import FULL, _Fakes, posting


class _Inner(LLMPort):
    async def invoke(self, request: Any, schema: type[BaseModel]) -> Any:
        return None


class _Cache:
    def __init__(self, hit: JobModel | None = None) -> None:
        self.hit = hit
        self.puts = 0

    def get(self, jd_sha256: str, prompt_version: str) -> JobModel | None:
        return self.hit

    def put(self, jd_sha256: str, prompt_version: str, model: JobModel) -> None:
        self.puts += 1


class _Counted(_Fakes):
    """Fakes whose extractor and writer dispatch through one counting port, as the bootstrap wires them."""

    def __init__(self, postings: list[ProviderPosting]) -> None:
        super().__init__(postings)
        self.llm = CountingLLMPort(_Inner())

    async def extract(self, chunks: JobChunks) -> JobModel:
        await self.llm.invoke(cast(Any, None), BaseModel)
        return await super().extract(chunks)

    async def tailor(self, job: Job) -> dict[str, str]:
        await self.llm.invoke(cast(Any, None), BaseModel)
        return await super().tailor(job)

    def wired(self, cache: _Cache | None = None) -> PipelinePorts:
        return replace(
            self.ports(),
            dispatched_calls=lambda: self.llm.dispatched_calls,
            cache=cache,
            prompt_version="v",
            seen=lambda keys: {},
        )


def _run(ports: PipelinePorts) -> Any:
    return asyncio.run(run_pipeline(ports, max_requests=1, backoff=0.0))


def test_report_model_calls_dispatched() -> None:  # S31-08
    miss = _Counted([posting("good")])
    report = _run(miss.wired(_Cache()))
    assert report.model_calls == miss.llm.dispatched_calls == 2  # extract + writer

    model = JobModel(countries=("CA",), required_skills=())
    hit = _Counted([posting("good")])
    cached = _run(hit.wired(_Cache(model)))
    assert hit.extracted == []  # the job-model cache answered
    assert cached.model_calls == hit.llm.dispatched_calls == 1  # only the writer reached the model

    skipped = _Counted([posting("seen-before")])
    ports = replace(skipped.wired(), seen=lambda keys: {k: "skipped" for k in keys})
    assert _run(ports).model_calls == skipped.llm.dispatched_calls == 0


def test_report_model_calls_legacy_count_without_counter() -> None:
    fakes = _Fakes([posting("good")])
    assert _run(fakes.ports()).model_calls == 2  # not wired: the logical count stays


def test_report_posting_detail_fields() -> None:  # S31-08
    fakes = _Fakes([posting("good"), posting("cleared", FULL + "\nSecurity clearance required\n")])

    async def tailor(job: Job) -> TailoredPosting:
        return TailoredPosting(
            files={"resume.txt": "r", "letter.txt": "l"},
            resume_flags=(),
            letter_flags=(),
            gate="passed",
            hard=(),
            gate_calls=0,
            facts_dropped=2,
        )

    ports = replace(
        fakes.ports(),
        tailor=tailor,
        profile=lambda: PrescreenProfile(frozenset({"python"}), has_clearance=False, citizenship_confirmed=False),
        seen=lambda keys: {},
    )
    report = _run(ports)
    by_reason = {o.reason: o for o in report.postings}
    shown = by_reason["hard_clearance"]
    assert (shown.prescreen, shown.matched, shown.missing) == (True, 0, 0)
    done = next(o for o in report.postings if o.last_step == "tailored")
    assert done.matched + done.missing >= 1 and done.matched >= 1
    assert done.documents == ("letter.txt", "resume.txt")
    assert done.facts_dropped == 2 and done.prescreen is False
    assert "Example good" not in report.model_dump_json()  # counts and file names only, no field values


def test_two_runs_built_in_one_process_keep_their_own_counts(tmp_path: Any) -> None:  # review-5 F6
    from job_automation.entrypoints import bootstrap
    from job_automation.entrypoints.config import AppSettings

    first = bootstrap.build_pipeline_ports(AppSettings(app_data_root=tmp_path / "a"), title="Dev", location="CA")
    counted: Any = cast(Any, first.dispatched_calls).wrap(_Inner())
    asyncio.run(counted.invoke(cast(Any, None), BaseModel))
    assert first.dispatched_calls is not None and first.dispatched_calls() == 1

    second = bootstrap.build_pipeline_ports(AppSettings(app_data_root=tmp_path / "b"), title="Dev", location="CA")
    assert second.dispatched_calls is not None and second.dispatched_calls() == 0  # nothing of the first run
    assert first.dispatched_calls() == 1  # building the second run did not reset the first
    asyncio.run(cast(Any, second.dispatched_calls).wrap(_Inner()).invoke(cast(Any, None), BaseModel))
    assert (first.dispatched_calls(), second.dispatched_calls()) == (1, 1)


def test_resume_keeps_the_query_of_the_run_being_resumed(tmp_path: Any) -> None:  # final review F12
    from job_automation.entrypoints import bootstrap
    from job_automation.entrypoints.config import AppSettings

    settings = AppSettings(app_data_root=tmp_path)
    first = bootstrap.build_pipeline_ports(settings, title="Data Engineer", location="Berlin, BE, DE")
    first.write("", "batch-1.json", [])  # the run folder exists once the first page is stored
    first.close()
    resumed = bootstrap.build_pipeline_ports(settings, title="Other", location="CA", run_id=first.run_id)
    assert (resumed.query.title, resumed.query.country_code, resumed.query.city) == ("Data Engineer", "DE", "Berlin")
    resumed.close()


def test_report_never_shows_a_fake_zero_facts_dropped() -> None:  # review-5 F2
    """The gated writer does not carry the brief's count yet: the report says None, never a fake 0."""
    fakes = _Fakes([posting("good")])

    async def tailor(job: Job) -> TailoredPosting:
        return TailoredPosting(
            files={"resume.txt": "r"}, resume_flags=(), letter_flags=(), gate="passed", hard=(), gate_calls=0
        )

    report = _run(replace(fakes.ports(), tailor=tailor, seen=lambda keys: {}))
    done = next(o for o in report.postings if o.last_step == "tailored")
    assert done.facts_dropped is None
