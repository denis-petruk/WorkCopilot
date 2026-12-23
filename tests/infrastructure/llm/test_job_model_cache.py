"""The run may reuse identical inference input, never another posting's identity or eligibility."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from job_automation.entrypoints import bootstrap
from job_automation.entrypoints.config import AppSettings
from job_automation.infrastructure.llm.job_inference import LLMJobModelExtractor, chunk_jd, job_model_input_digest
from job_automation.infrastructure.storage.sqlite import SQLiteJobModelCache
from job_automation.jobs.domain.models import JobModel
from job_automation.jobs.ports import JobChunks
from job_automation.shared.llm_trace import TracePublisher
from tests.support.run_rig import run_rig
from tests.support.sample_data import Recorded


def test_a_run_reuses_exact_text_only_and_keeps_each_postings_own_facts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = run_rig(monkeypatch, tmp_path, jobs=3)
    text = "Position Summary\n{}\nQualifications\n- Experience with {}.\n"
    parts = [("One.", "Python"), ("Another.", "Python"), ("One.", "Docker")]
    for row, (summary, skill) in zip(rig.rows, parts, strict=True):
        row["content"] = text.format(summary, skill)
        row["company_name"] = f"Employer {row['id']}"
    rig.owner.decisions = ["skip"] * 3
    asked: list[str] = []

    def count(schema: str, body: str) -> None:
        asked.append(schema)

    rig.wire.fault = count
    assert rig.run().ok
    assert asked.count("JobModelExtraction") == 2  # the changed qualification is still read
    texts = [json.loads(path.read_text())["company"] for path in rig.settings.app_data_root.rglob("jd.json")]
    assert sorted(texts) == ["Employer 1", "Employer 2", "Employer 3"]


def test_different_runtime_settings_miss_same_input(tmp_path: Path) -> None:
    settings = AppSettings(app_data_root=tmp_path / "app")
    cache = SQLiteJobModelCache(bootstrap.app_database(settings))
    digest = job_model_input_digest(JobChunks(requirements="Experience with Python."))
    cache.put(digest, bootstrap._cache_version(settings), JobModel(title="cached"))
    for changes in (
        {"nvidia_extract_model": "another-model"},
        {"llm_num_ctx": settings.llm_num_ctx + 1024},
        {"job_extraction_max_tokens": settings.job_extraction_max_tokens + 100},
        {"llm_temperature": settings.llm_temperature + 0.5},
    ):
        assert cache.get(digest, bootstrap._cache_version(settings.model_copy(update=changes))) is None, changes
    assert cache.get(digest, bootstrap._cache_version(settings)) is not None


def test_distinct_evidence_cannot_share_a_digest() -> None:
    base = JobChunks(requirements="Experience with Python.", about_company="Our company operates in Canada.")
    changes = {
        "requirements": "Experience with SQL.", "about_company": "Our company operates in the United States.",
        "unlabeled": "Sponsorship is not offered.", "responsibilities": "Build Python services.",
        "keywords": "Python, SQL",
    }  # fmt: skip
    payloads = [base, *(base.model_copy(update={key: value}) for key, value in changes.items())]
    assert len({job_model_input_digest(chunks) for chunks in payloads}) == len(payloads)


def test_the_extraction_trace_row_holds_no_posting_text() -> None:
    rows: list[dict[str, object]] = []
    model = Recorded([{"required_skills": [{"name": "Python"}]}])
    extractor = LLMJobModelExtractor(model, trace_publisher=TracePublisher(rows.append), model_name="m")

    asyncio.run(extractor.extract(chunk_jd("Requirements\n- Python for zephyr pipelines\n", ())))

    (row,) = rows
    assert row["workflow"] == "job_search" and "zephyr" not in json.dumps(row)
