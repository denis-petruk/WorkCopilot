"""Stage 20 writer v3: one call, size guard, typed failure on v2 string bullets (synthetic data)."""

from __future__ import annotations

import asyncio
import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from job_automation.benchmarks.tailor import CASES_ROOT, build_candidate, build_job
from job_automation.infrastructure.llm.tailoring import TAILORING_VERSION, LLMTailoringWriter
from job_automation.infrastructure.storage.document_repo import FileDocumentRepository
from job_automation.shared.llm import LLMError, LLMRequest, LLMResult, LLMSchemaError, UsageSnapshot
from job_automation.shared.llm_counting import CountingLLMPort
from job_automation.tailoring import service as service_module
from job_automation.tailoring.service import TailoringService

_CASE: dict[str, Any] = json.loads((CASES_ROOT / "tuning" / "cases-v1.json").read_text(encoding="utf-8"))["cases"][0]
_LETTER = "Paragraph one.\n\nParagraph two.\n\nParagraph three.\n\nParagraph four."


class _Scripted:
    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        try:
            parsed = schema.model_validate(self.payload)
        except ValidationError as exc:
            raise LLMSchemaError("tailoring:invalid_output") from exc
        return LLMResult(
            request_id=request.request_id, parsed=parsed, model_name="scripted",
            usage=UsageSnapshot(calls=1, prompt_tokens=1, completion_tokens=1),
        )  # fmt: skip

    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload


def _payload(bullet: Any) -> dict[str, Any]:
    return {"resume": {"summary": "Backend developer.", "positions": [{"position_id": "pos-api", "bullets": [bullet]}]},
            "letter": _LETTER}  # fmt: skip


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


_DAY = date(2026, 12, 12)
_FACT = {"fact_id": "f1", "text": "Built a REST API in Python"}


def _job(extra: str = "", terms: tuple[str, ...] = ()) -> Any:
    base = _CASE["job"]
    spec = {**base, "description": base["description"] + extra, "terms": [*base["terms"], *terms]}
    return build_job("job-0", spec)


def _service(
    tmp_path: Path, payload: dict[str, Any], *, msc: bool = False, day: date = _DAY
) -> tuple[TailoringService, CountingLLMPort]:
    llm = CountingLLMPort(_Scripted(payload), record_requests=True)
    data = json.loads(json.dumps(_CASE["candidate"]))
    if msc:
        data["education"].append({
            "education_id": "edu-2", "institution": "Harbor College", "program": "Computer Science",
            "credential": "MSc", "end_date": "2027-06", "end_date_status": "expected",
        })  # fmt: skip
    candidate = build_candidate(data)
    service = TailoringService(
        port=LLMTailoringWriter(llm), repository=FileDocumentRepository(tmp_path / "data"),
        candidate=lambda: candidate, today=lambda: day,
    )  # fmt: skip
    return service, llm


def _with_letter(letter: str, summary: str = "Backend developer.") -> dict[str, Any]:
    payload = _payload(_FACT)
    payload["letter"] = letter
    payload["resume"]["summary"] = summary
    return payload


def test_letter_posting_only_tech_sentence_removed(tmp_path: Path) -> None:
    """TW-01"""
    letter = "I build APIs in Python.\n\nI also run Kubernetes clusters daily."
    service, _ = _service(tmp_path, _with_letter(letter))
    pair = asyncio.run(service.tailor(_job(" Kubernetes is a plus.", ("Kubernetes",)), "advance"))
    assert pair is not None
    assert "Kubernetes" not in pair.letter.text and "Python" in pair.letter.text
    assert "unsupported_tech" in pair.letter.flags


def test_completed_expected_credential_removed(tmp_path: Path) -> None:
    """TW-02"""
    letter = "I completed my MSc in Computer Science.\n\nI build APIs in Python."
    service, llm = _service(tmp_path, _with_letter(letter), msc=True)
    pair = asyncio.run(service.tailor(_job(), "advance"))
    assert pair is not None and "MSc" not in pair.letter.text
    assert "status_mismatch" in pair.letter.flags
    user = next(m.content for m in llm.recorded_requests[0].messages if m.role == "user")
    assert "expected, ends 2027-06" in user


def test_service_allowed_text_excludes_posting(tmp_path: Path) -> None:
    """TW-03"""
    service, _ = _service(tmp_path, _with_letter(_LETTER, "Cut costs by 73%."))
    pair = asyncio.run(service.tailor(_job(" Candidates cut costs by 73%."), "advance"))
    assert pair is not None and "unsupported_number" in pair.resume.flags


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


def test_digest_ignores_date_tracks_version(tmp_path: Path) -> None:
    """TW-05 support"""
    service, llm = _service(tmp_path, _payload(_FACT), day=_DAY)
    job = build_job("job-0", _CASE["job"])
    first = asyncio.run(service.tailor(job, "advance"))
    later, _ = _service(tmp_path, _payload(_FACT), day=date(2026, 12, 13))
    again = asyncio.run(later.tailor(job, "advance"))
    assert llm.dispatched_calls == 1 and first == again
    assert service_module._DIGEST_VERSION == TAILORING_VERSION


def test_letter_four_paragraphs_company_first_last() -> None:
    """TW-06"""
    letter: str = _CASE["responses"][0]["letter"]
    paragraphs = letter.split("\n\n")
    assert len(paragraphs) == 4 and 260 <= len(letter.split()) <= 300
    company = _CASE["job"]["company"]
    assert company in paragraphs[0] and company in paragraphs[-1]


def test_letter_shape_clean_through_service(tmp_path: Path) -> None:
    """TW-06"""
    letter: str = _CASE["responses"][0]["letter"]
    service, _ = _service(tmp_path, _with_letter(letter))
    job = build_job("job-0", _CASE["job"])
    pair = asyncio.run(service.tailor(job, "advance"))
    assert pair is not None
    assert "letter_shape" not in pair.letter.flags
    assert 230 <= len(pair.letter.text.split()) <= 320
    stored = service.repository.latest(job.job_id)
    assert stored is not None


@pytest.mark.parametrize("split", ["tuning", "held-out"])
def test_bench_03_tailor_v3(split: str) -> None:
    """All ACs"""
    from job_automation.benchmarks.tailor import run_benchmark, summarize

    results = run_benchmark(split)
    metrics = summarize(results)
    assert [r.case_id for r in results if not (r.calls_ok and r.handoff_ok and r.untouched_ok and r.render_ok)] == []
    assert metrics["unsupported_after_drop"] == 0.0 and metrics["unsupported_claim_rate"] == 0.0
    assert metrics["invented_detected"] == 1.0 and metrics["bullets_fact_linked"] == 1.0
    assert metrics["letter_in_range"] == 1.0 and metrics["calls_per_item"] >= 1.0


def _max_request() -> Any:
    from job_automation.tailoring.documents import ModelBrief, TailoringFacts
    from job_automation.tailoring.service import TailorInput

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
