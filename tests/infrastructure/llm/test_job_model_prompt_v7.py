"""Job model prompt v7: version, output schema and few-shot pair (S27-01)."""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import replace
from pathlib import Path

from langchain_core.prompts import ChatPromptTemplate

from job_automation.infrastructure.llm.job_inference import (
    _JOB_MODEL_PROMPT,
    _JOB_MODEL_RULES,
    JOB_MODEL_VERSION,
    LLMJobModelExtractor,
)
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase, SQLiteJobModelCache
from job_automation.jobs.application.pipeline import run_pipeline
from job_automation.jobs.domain.models import JobModel
from job_automation.shared.llm import LLMMessage
from tests.support.job_extractor_fakes import CHUNKS, _Port, payload
from tests.support.pipeline_fakes import FULL, _Fakes, posting


def _messages() -> tuple[LLMMessage, ...]:
    port = _Port(payload())
    asyncio.run(LLMJobModelExtractor(port).extract(CHUNKS))
    return port.requests[0].messages


_NEW_FIELDS = ("requirement_lines", "duty_lines", "preferred_lines", "non_skill_requirements")


def test_version_and_fewshot_fields() -> None:  # S27-01
    assert JOB_MODEL_VERSION == "job-model-extract-v7"
    assert isinstance(_JOB_MODEL_PROMPT, ChatPromptTemplate)
    messages = _messages()
    assert "list every name" in messages[0].content
    shots = [m for m in messages if m.role == "assistant"]
    assert len(shots) == 1
    example = json.loads(shots[0].content)
    assert all(field in example for field in _NEW_FIELDS)
    assert example["non_skill_requirements"] and "any_of" in example["non_skill_requirements"][0]
    assert any(item["kind"] == "degree" and item["any_of"] for item in example["non_skill_requirements"])
    assert all(field in _JOB_MODEL_RULES for field in _NEW_FIELDS)


def test_v6_cache_row_not_returned(tmp_path: Path) -> None:  # S27-01
    database = SQLiteDatabase(tmp_path / "app.db")
    database.apply_migrations()
    cache = SQLiteJobModelCache(database)
    digest = hashlib.sha256(FULL.encode()).hexdigest()
    cache.put(digest, "job-model-extract-v6", JobModel(countries=("ZZ",)))
    fakes = _Fakes([posting("a")])
    ports = replace(fakes.ports(), cache=cache, prompt_version=JOB_MODEL_VERSION)
    asyncio.run(run_pipeline(ports, max_requests=3, backoff=0.0))
    assert len(fakes.extracted) == 1
    stored = cache.get(digest, JOB_MODEL_VERSION)
    assert stored is not None and stored.countries == ("CA",)

