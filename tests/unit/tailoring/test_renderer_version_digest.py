"""Tailoring cache key: renderer version joins the digest (S25-06)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from job_automation.benchmarks.tailor import build_job
from job_automation.tailoring.application import service as service_module
from tests.support.tailoring_fakes import _CASE, _payload, _service


def _run(tmp_path: Path, bump: bool, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str, int]:
    service, llm = _service(tmp_path, _payload({"fact_id": "f1", "text": "Built a REST API in Python"}))
    job = build_job("job-0", _CASE["job"])
    first = service._input(job)[1]
    asyncio.run(service.tailor(job, "advance"))
    if bump:
        current: str = vars(service_module)["RESUME_RENDERER_VERSION"]
        bumped = f"{current}-bumped"
        monkeypatch.setattr(service_module, "RESUME_RENDERER_VERSION", bumped)
    second = service._input(job)[1]
    before = llm.dispatched_calls
    asyncio.run(service.tailor(job, "advance"))
    return first, second, llm.dispatched_calls - before


def test_renderer_version_bump_invalidates_pair(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S25-06"""
    first, second, calls = _run(tmp_path, True, monkeypatch)
    assert first != second and calls == 1


def test_same_renderer_version_reuses_pair(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S25-06"""
    first, second, calls = _run(tmp_path, False, monkeypatch)
    assert first == second and calls == 0
