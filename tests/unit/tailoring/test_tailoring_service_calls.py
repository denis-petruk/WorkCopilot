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
    assert request.trace_meta["system_chars"] == len(system) and request.trace_meta["user_chars"] <= 8_000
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
        posting="p" * 2_200, facts="f" * 3_600, fact_ids=("F1",), dropped=0,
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
    assert 5_800 < len(user) <= 8_000 + 200
    asyncio.run(writer.revise(request, "letter", "c" * 1_500, "make it shorter"))
    assert llm.dispatched_calls == 2


def test_writer_system_prompt_within_budget() -> None:
    """S29-03"""
    from job_automation.infrastructure.llm.tailoring import _RULES, _WRITER_PROMPT

    system = _WRITER_PROMPT.format_messages(rules=_RULES, request="r", blocks="b")[0].content
    assert isinstance(system, str) and len(system) <= 3_200
    assert "portfolio" in system and "duties" in system


def test_strict_vocabulary_allows_alias_or_family_of_cited_tool() -> None:
    """S29-03"""
    from job_automation.infrastructure.llm.tailoring import _RULES

    strict = _RULES.split("Strict vocabulary:")[1].split("Bullets:")[0]
    assert "alias" in strict and "family" in strict
    assert "code-generation tools" in _RULES and "assisted tooling" not in _RULES
    assert len(_RULES) <= 2_400


def test_writer_messages_from_chat_prompt_template() -> None:
    """S29-06"""
    from job_automation.infrastructure.llm.tailoring import _REQUESTS, _RULES, _WRITER_PROMPT, TAILORING_VERSION

    assert TAILORING_VERSION == "tailoring-draft-v4"
    request = _max_request()
    llm = CountingLLMPort(_Scripted(_payload(_FACT)), record_requests=True)
    asyncio.run(LLMTailoringWriter(llm).draft(request))
    sent = llm.recorded_requests[0]
    user = str(next(m.content for m in sent.messages if m.role == "user"))
    lead = _REQUESTS["draft"] + "\n\n"
    assert user.startswith(lead)
    expected = _WRITER_PROMPT.format_messages(rules=_RULES, request=_REQUESTS["draft"], blocks=user[len(lead) :])
    assert [m.content for m in sent.messages] == [m.content for m in expected]
    assert sent.messages[0].cacheable and sent.cache_key == TAILORING_VERSION


def _bi_candidate() -> Any:
    import json

    data = json.loads(json.dumps(_CASE["candidate"]))
    data["professional_summary"] = "Analyst turning messy data into dashboards."
    data["employment"] = [
        {
            "employment_id": f"emp-{n}", "company": f"Company{n}",
            "positions": [{
                "position_id": f"pos-{n}", "title": "Analyst", "start_date": f"20{15 + n}-01",
                "end_date": f"20{15 + n}-12", "is_current": False,
                "highlights": [f"Handled generic task number {n}{k} " + "with the wider team " * 10 for k in range(4)],
            }],
        }
        for n in range(4)
    ]  # fmt: skip
    for skill in data["skills"]:
        skill["position_ids"] = []
    data["education"][0]["coursework"] = ["Database Systems (SQL, T-SQL)"]
    data["credentials"] = [{
        "credential_id": "cr-1", "name": "Data Visualization", "issuer": "Acme", "date": "2022-05",
        "description": "Tableau and Excel dashboards",
    }]  # fmt: skip
    return build_candidate(data)


def _bi_rig(tmp_path: Path, payload: dict[str, Any], llm_wrap: Any = None, **kw: Any) -> Any:
    candidate = _bi_candidate()
    llm = CountingLLMPort(_Scripted(payload), record_requests=True)
    service = TailoringService(
        port=LLMTailoringWriter(llm if llm_wrap is None else llm_wrap(llm)),
        repository=FileDocumentRepository(tmp_path / "data"),
        candidate=lambda: candidate, today=lambda: date(2026, 1, 15), **kw,
    )  # fmt: skip
    return service, llm, build_job("job-bi", {**_CASE["job"], "terms": ["SQL", "Tableau", "Excel"]})


def test_brief_keeps_relevant_tail_facts(tmp_path: Path) -> None:
    """S29-02"""
    service, llm, job = _bi_rig(tmp_path, _payload(_FACT))
    asyncio.run(service.tailor(job, "advance"))
    request = llm.recorded_requests[0]
    user = str(next(m.content for m in request.messages if m.role == "user"))
    assert "Database Systems (SQL, T-SQL)" in user and "Tableau and Excel" in user
    assert "Analyst turning messy data into dashboards." in user
    in_profile = 16 + 1 + 1 + 1
    meta = request.trace_meta
    assert meta["facts_dropped"] > 0 and meta["facts_dropped"] == in_profile - meta["fact_count"]


def test_fresh_posting_one_writer_call(tmp_path: Path) -> None:
    """S29-06"""
    service, llm, job = _bi_rig(tmp_path, _payload(_FACT))
    assert asyncio.run(service.tailor(job, "advance")) is not None and llm.dispatched_calls == 1
    assert asyncio.run(service.tailor(job, "advance")) is not None and llm.dispatched_calls == 1


def test_writer_trace_row_counts_bullets_dropped(tmp_path: Path) -> None:
    """S29-05"""
    from job_automation.infrastructure.tracing.trace_sink import JsonlTraceSink, TracingLLMPort, read_recent_traces

    payload = {
        "resume": {"summary": "Analyst.", "positions": [
            {"position_id": "pos-3", "bullets": [
                {"fact_id": "F1", "text": "Built Kubernetes reports"},
                {"fact_id": "F1", "text": "Handled generic task number 30 for 73% of teams"},
            ]},
            {"position_id": "pos-2", "bullets": [{"fact_id": "F1", "text": "Handled generic task number 31"}]},
        ]},
        "letter": "Paragraph one.\n\nParagraph two.\n\nParagraph three.\n\nParagraph four.",
    }  # fmt: skip
    traces = tmp_path / "traces"

    def wrap(llm: Any) -> Any:
        return TracingLLMPort(llm, JsonlTraceSink(traces), workflow="tailoring", role="MODEL_WRITER", model="m")

    service, _, job = _bi_rig(tmp_path, payload, llm_wrap=wrap, term_kin=lambda terms: {})
    asyncio.run(service.tailor(job, "advance"))
    rows = [r for r in read_recent_traces(traces, limit=10) if r.get("event") == "call.completed"]
    assert rows and rows[0]["trace_meta"]["bullets_dropped"] == 3
    assert all(type(v) is int for v in rows[0]["trace_meta"].values())


def _pg_rig(tmp_path: Path, bullet: str, fact: str = "Tuned Postgres queries for the orders database") -> Any:
    import json

    from job_automation.infrastructure.tracing.trace_sink import JsonlTraceSink, TracingLLMPort
    from job_automation.skills.domain.resolver import skill_kin
    from job_automation.skills.domain.seed import build_seed_catalog

    data = json.loads(json.dumps(_CASE["candidate"]))
    data["employment"] = [{
        "employment_id": "emp-0", "company": "Company0",
        "positions": [{
            "position_id": "pos-0", "title": "Analyst", "start_date": "2020-01", "end_date": "2020-12",
            "is_current": False, "highlights": [fact],
        }],
    }]  # fmt: skip
    data["skills"] = [{"candidate_skill_id": "csk-0", "name": "PostgreSQL", "position_ids": ["pos-0"]}]
    data["education"] = []
    payload = {
        "resume": {"summary": "Analyst.", "positions": [
            {"position_id": "pos-0", "bullets": [{"fact_id": "F1", "text": bullet}]},
        ]},
        "letter": "Paragraph one.\n\nParagraph two.\n\nParagraph three.\n\nParagraph four.",
    }  # fmt: skip
    candidate = build_candidate(data)
    traces = tmp_path / "traces"
    llm = TracingLLMPort(
        CountingLLMPort(_Scripted(payload), record_requests=True), JsonlTraceSink(traces),
        workflow="tailoring", role="MODEL_WRITER", model="m",
    )  # fmt: skip
    catalog = build_seed_catalog()
    service = TailoringService(
        port=LLMTailoringWriter(llm), repository=FileDocumentRepository(tmp_path / "data"),
        candidate=lambda: candidate, today=lambda: date(2026, 1, 15),
        term_kin=lambda terms: skill_kin(catalog, terms),
    )  # fmt: skip
    return service, traces, build_job("job-pg", {**_CASE["job"], "terms": ["PostgreSQL"]})


def _dropped(traces: Path) -> int:
    from job_automation.infrastructure.tracing.trace_sink import read_recent_traces

    rows = [r for r in read_recent_traces(traces, limit=10) if r.get("event") == "call.completed"]
    return int(rows[0]["trace_meta"]["bullets_dropped"])


def test_bullet_alias_of_fact_tool_not_in_profile_skills_kept(tmp_path: Path) -> None:
    """S29-05 (FR1)"""
    service, traces, job = _pg_rig(tmp_path, "Tuned PostgreSQL queries for the orders database")
    pair = asyncio.run(service.tailor(job, "advance"))
    assert pair is not None and _dropped(traces) == 0
    assert "Tuned PostgreSQL queries for the orders database" in pair.resume.text


def test_bullet_tool_outside_fact_kin_still_dropped_with_fact_alias(tmp_path: Path) -> None:
    """S29-05 (FR1)"""
    service, traces, job = _pg_rig(tmp_path, "Tuned SQLite queries for the orders database")
    asyncio.run(service.tailor(job, "advance"))
    assert _dropped(traces) == 1
