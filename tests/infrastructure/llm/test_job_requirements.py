"""Offline verification of bounded job-title expansion and the retired stage-10 extraction path."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest
from pydantic import BaseModel

from job_automation.infrastructure.llm.job_inference import JobQueryExpansionDTO, LLMJobQueryExpansion
from job_automation.jobs.domain.models import SearchTarget
from job_automation.jobs.ports import ExpansionOption, ExpansionRequest, JobExpansionError
from job_automation.shared.llm import LLMRequest, LLMResult, UsageSnapshot


class _ExpansionPort:
    def __init__(self, dto: JobQueryExpansionDTO | None = None, *, error: Exception | None = None) -> None:
        self.dto = dto
        self.error = error
        self.requests: list[LLMRequest] = []

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        assert self.dto is not None
        return LLMResult(
            request_id=request.request_id,
            parsed=self.dto,
            model_name="fake-extract",
            usage=UsageSnapshot(calls=1, prompt_tokens=10, completion_tokens=4),
        )


def _option(option_id: str, title: str) -> ExpansionOption:
    return ExpansionOption(
        option_id=option_id,
        base_target=SearchTarget(title="Python Developer"),
        proposed_target=SearchTarget(title=title),
        relation="alias",
    )


def test_expansion_selects_only_supplied_option_ids() -> None:
    port = _ExpansionPort(JobQueryExpansionDTO(schema_version=1, option_ids=["opt-a", "opt-a"]))
    adapter = LLMJobQueryExpansion(port)
    request = ExpansionRequest(pass_number=1, options=(_option("opt-a", "Software Engineer"),))
    assert asyncio.run(adapter.propose(request)).option_ids == ("opt-a",)
    assert port.requests[0].schema_name == "JobQueryExpansion"

    unknown = LLMJobQueryExpansion(_ExpansionPort(JobQueryExpansionDTO(schema_version=1, option_ids=["opt-z"])))
    with pytest.raises(JobExpansionError):
        asyncio.run(unknown.propose(request))


def test_expansion_without_options_makes_no_model_call() -> None:
    port = _ExpansionPort()
    adapter = LLMJobQueryExpansion(port)
    assert asyncio.run(adapter.propose(ExpansionRequest(pass_number=2, options=()))).option_ids == ()
    assert port.requests == []


def test_no_repair_symbols_remain() -> None:  # SCE-03
    src = Path(__file__).resolve().parents[2] / "src"
    pattern = re.compile(r"LLMJobRequirementsExtractor|repaired")
    hits = [p.name for p in src.rglob("*.py") if pattern.search(p.read_text("utf-8"))]
    assert hits == []
