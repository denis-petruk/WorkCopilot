"""The run may reuse identical inference input, never another posting's identity or eligibility."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from job_automation.entrypoints import bootstrap
from job_automation.entrypoints.config import AppSettings
from job_automation.infrastructure.llm.job_inference import (
    JOB_MODEL_VERSION,
    LLMJobModelExtractor,
    chunk_jd,
    job_model_input_digest,
)
from job_automation.jobs.application.pipeline import PipelinePorts, posting_key, run_pipeline
from job_automation.jobs.domain.models import (
    JobAlias,
    JobLocation,
    JobModel,
    JobPostingFacts,
    JobSourceKey,
    ProviderPosting,
)
from job_automation.jobs.ports import JobChunks, SearchQuery
from job_automation.shared.llm_trace import TracePublisher
from tests.support.pipeline_fakes import _Auth, _Fakes
from tests.support.sample_data import Recorded


def _posting(number: int, country: str, summary: str, skill: str = "Python") -> ProviderPosting:
    url = f"https://job-boards.greenhouse.io/example/jobs/{number}"
    return ProviderPosting(
        alias=JobAlias(source=JobSourceKey(provider="greenhouse", provider_job_id=f"example:{number}"), url=url),
        apply_url=url,
        description=f"Position Summary\n{summary}\nQualifications\n- Experience with {skill}.\n",
        facts=JobPostingFacts(
            title=f"Software Engineer {number}", company=f"Employer {number}",
            location=JobLocation(country_code=country), remote_country_codes=(country,), work_mode="remote",
        ),
    )


def test_a_run_reuses_exact_chunks_only_and_keeps_each_eligibility_and_quote(
    tmp_path: Path,
) -> None:
    first = _posting(1, "CA", "A public role summary.")
    second = _posting(2, "US", "A different summary removed by the chunker.")
    changed = _posting(3, "CA", "A public role summary.", "SQL")
    both = [first, second, changed]
    recorded = Recorded([{"required_skills": [{"name": "Python"}]}, {"required_skills": [{"name": "SQL"}]}])
    fakes = _Fakes([])

    async def search(query: SearchQuery) -> list[ProviderPosting]:
        assert query.offset == 0
        return both

    def build(settings: AppSettings, **kwargs: Any) -> PipelinePorts:
        pipeline = bootstrap.build_pipeline_ports(settings, **kwargs)
        assert pipeline.cache is not None and pipeline.cache_input_digest is not None
        assert first.description and second.description and changed.description
        first_key = pipeline.cache_input_digest(pipeline.chunk(first.description))
        assert first_key == pipeline.cache_input_digest(pipeline.chunk(second.description))
        assert first_key != pipeline.cache_input_digest(pipeline.chunk(changed.description))
        # Old rows were keyed using raw JD and only a prompt version, without the runtime settings contract.
        pipeline.cache.put(hashlib.sha256(first.description.encode()).hexdigest(), JOB_MODEL_VERSION, JobModel())
        pipeline.cache.put(first_key, JOB_MODEL_VERSION, JobModel())
        return replace(
            pipeline, search=search, ready=lambda: None, profile=None, background=None,
            evidence=lambda: (lambda q: q.name in {"Python", "SQL"}, (_Auth("CA"),)),
            extractor=LLMJobModelExtractor(recorded), tailor=fakes.tailor,
        )

    settings = AppSettings(app_data_root=tmp_path / "app")
    ports = build(settings, title="Software Engineer", location="CA", greenhouse_board="example",
                  form_sites=frozenset({"greenhouse"}))  # fmt: skip
    asyncio.run(run_pipeline(ports, max_requests=1, backoff=0))
    [report_file] = settings.app_data_root.rglob("report.json")
    assert recorded.used == 2  # first+second reused; the changed qualification still extracts
    report = json.loads(report_file.read_text())
    assert report["counts"]["screened"] == 3 and report["counts"]["eligible"] == 2
    assert [p["reason"] for p in report["postings"]].count("hard_country") == 1
    for posting, country, skill in ((first, "CA", "Python"), (second, "US", "Python"), (changed, "CA", "SQL")):
        key = hashlib.sha256(posting_key(posting).encode()).hexdigest()[:12]
        model = json.loads((report_file.parent / key / "job.json").read_text())
        jd = json.loads((report_file.parent / key / "jd.json").read_text())
        assert model["company"] == posting.facts.company and model["countries"] == [country]
        assert model["requirements"] == [f"- Experience with {skill}."]
        assert jd["text"] == posting.description
    assert len(fakes.tailored) == 1 and report["counts"]["applied"] == 0


def test_different_runtime_settings_miss_same_input(tmp_path: Path) -> None:
    settings = AppSettings(app_data_root=tmp_path / "app")
    digest = job_model_input_digest(JobChunks(requirements="Experience with Python."))

    def cached(update: Mapping[str, object], store: JobModel | None = None) -> JobModel | None:
        ports = bootstrap.build_pipeline_ports(
            settings.model_copy(update=update), title="Software Engineer", location="CA"
        )
        try:
            assert ports.cache is not None
            if store:
                ports.cache.put(digest, ports.prompt_version, store)
            return ports.cache.get(digest, ports.prompt_version)
        finally:
            ports.close()

    assert cached({}, JobModel(title="cached")) is not None
    for changes in (
        {"nvidia_extract_model": "another-model"},
        {"llm_num_ctx": settings.llm_num_ctx + 1024},
        {"job_extraction_max_tokens": settings.job_extraction_max_tokens + 100},
        {"llm_temperature": settings.llm_temperature + 0.5},
    ):
        assert cached(changes) is None, changes
    assert cached({}) is not None


def test_distinct_evidence_cannot_share_a_digest() -> None:
    base = JobChunks(requirements="Experience with Python.", about_company="Our company operates in Canada.")
    changes = {
        "requirements": "Experience with SQL.", "about_company": "Our company operates in the United States.",
        "unlabeled": "Sponsorship is not offered.", "responsibilities": "Build Python services.",
        "keywords": "Python, SQL",
    }  # fmt: skip
    payloads = [base, *(base.model_copy(update={key: value}) for key, value in changes.items())]
    assert len({job_model_input_digest(chunks) for chunks in payloads}) == len(payloads)


def test_the_extraction_trace_row_counts_what_was_read_and_holds_no_posting_text() -> None:
    rows: list[dict[str, object]] = []
    model = Recorded([{"required_skills": [{"name": "Python"}]}])
    extractor = LLMJobModelExtractor(model, trace_publisher=TracePublisher(rows.append), model_name="m")

    asyncio.run(extractor.extract(chunk_jd("Requirements\n- Python for zephyr pipelines\n", ())))

    (row,) = rows
    counts = row["trace_meta"]
    assert isinstance(counts, dict) and counts["requirements_n"] == 1
    assert row["workflow"] == "job_search" and "zephyr" not in json.dumps(row)
