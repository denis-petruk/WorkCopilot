"""Tailoring service: draft and revise call budget and errors."""

from __future__ import annotations

import asyncio
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from job_automation.benchmarks.tailor import build_candidate, build_job
from job_automation.infrastructure.llm.tailoring import LLMTailoringWriter
from job_automation.infrastructure.storage.document_repo import FileDocumentRepository
from job_automation.shared.llm import LLMError
from job_automation.shared.llm_counting import CountingLLMPort
from job_automation.tailoring.application.service import TailoringService
from tests.support.tailoring_fakes import _CASE, _FACT, _job, _payload, _Scripted, _service, _with_letter


def _rig(
    tmp_path: Path, payload: dict[str, Any], day: date = date(2026, 1, 15), **kw: Any
) -> tuple[TailoringService, CountingLLMPort]:
    llm = CountingLLMPort(_Scripted(payload), record_requests=True)
    candidate = build_candidate(_CASE["candidate"])
    service = TailoringService(
        port=LLMTailoringWriter(llm, **kw), repository=FileDocumentRepository(tmp_path / "data"),
        candidate=lambda: candidate, today=lambda: day,
    )  # fmt: skip
    return service, llm


def test_draft_exactly_one_call_and_sizes(tmp_path: Path) -> None:
    """TW-05"""
    service, llm = _rig(tmp_path, _payload({"fact_id": "f1", "text": "Built a REST API in Python"}))
    pair = asyncio.run(service.tailor(build_job("job-0", _CASE["job"]), "advance"))
    assert pair is not None and llm.dispatched_calls == 1
    request = llm.recorded_requests[0]
    system, user = (next(m.content for m in request.messages if m.role == r) for r in ("system", "user"))
    assert len(system) <= 2_400 and "<context>" in user
    assert user.index("<untrusted_posting>") < user.index("<context>") < user.index("<facts>")
    assert request.trace_meta["system_chars"] == len(system) and request.trace_meta["user_chars"] <= 4_500
    assert all(type(v) is int for v in request.trace_meta.values())


def test_invalid_output_typed_error_no_repair(tmp_path: Path) -> None:
    """TW-05"""
    service, llm = _rig(tmp_path, _payload("Built a REST API in Python"))
    with pytest.raises(LLMError):
        asyncio.run(service.tailor(build_job("job-0", _CASE["job"]), "advance"))
    assert llm.dispatched_calls == 1 and not list((tmp_path / "data").rglob("*.json"))


def test_over_budget_raises_overflow_without_call(tmp_path: Path) -> None:
    """TW-05"""
    service, llm = _rig(tmp_path, _payload({"fact_id": "f1", "text": "x"}), max_chars=50)
    with pytest.raises(LLMError):
        asyncio.run(service.tailor(build_job("job-0", _CASE["job"]), "advance"))
    assert llm.dispatched_calls == 0


def test_revise_one_call_same_rules(tmp_path: Path) -> None:
    """TW-05"""
    letter = "I build APIs in Python.\n\nI also run Kubernetes clusters daily."
    service, llm = _service(tmp_path, _with_letter(letter))
    job = _job(" Kubernetes is a plus.", ("Kubernetes",))
    asyncio.run(service.tailor(job, "advance"))
    pair = asyncio.run(service.revise(job, "letter", "tighten"))
    assert llm.dispatched_calls == 2 and pair.letter.revision == 2
    assert "Kubernetes" not in pair.letter.text and "unsupported_tech" in pair.letter.flags
    draft_req, revise_req = llm.recorded_requests
    assert draft_req.messages[0].content == revise_req.messages[0].content

    def facts(req: Any) -> str:
        user = str(next(m.content for m in req.messages if m.role == "user"))
        return user[user.index("<facts>") : user.index("</facts>")]

    assert facts(draft_req) == facts(revise_req)


def _max_request() -> Any:
    from job_automation.tailoring.domain.documents import ModelBrief, TailoringFacts
    from job_automation.tailoring.ports import TailorInput

    facts = TailoringFacts(header=(), education=(), positions=(), skills=())
    brief = ModelBrief(
        posting="p" * 1_600, facts="f" * 2_700, fact_ids=("F1",), dropped=0,
    )  # fmt: skip
    return TailorInput(
        job_id="job-0", title="t", company="c", description="d", terms=(), evidence=facts,
        context="Date: 2026-12-12", brief=brief,
    )  # fmt: skip


def test_max_size_draft_and_revise_fit_budget() -> None:
    """TW-05"""
    request = _max_request()
    llm = CountingLLMPort(_Scripted(_payload(_FACT)), record_requests=True)
    writer = LLMTailoringWriter(llm)
    asyncio.run(writer.draft(request))
    assert llm.dispatched_calls == 1
    user = next(m.content for m in llm.recorded_requests[0].messages if m.role == "user")
    assert 4_300 < len(user) <= 4_500 + 200
    asyncio.run(writer.revise(request, "letter", "c" * 1_500, "make it shorter"))
    assert llm.dispatched_calls == 2
