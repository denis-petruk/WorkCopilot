"""Letter and credential rules enforced by the tailoring service."""

from __future__ import annotations

import asyncio
from datetime import date
from pathlib import Path
from typing import Any

from job_automation.benchmarks.tailor import build_job
from job_automation.infrastructure.llm.tailoring import TAILORING_VERSION
from job_automation.tailoring.application import service as service_module
from tests.support.tailoring_fakes import _CASE, _DAY, _FACT, _LETTER, _job, _payload, _service, _with_letter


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


def _five_position_service(tmp_path: Path, letter: str) -> Any:
    """Profile with five positions: the oldest (HTML5 and Docker) is outside the four selected ones."""
    import json

    from job_automation.benchmarks.tailor import build_candidate
    from job_automation.infrastructure.llm.tailoring import LLMTailoringWriter
    from job_automation.infrastructure.storage.document_repo import FileDocumentRepository
    from job_automation.shared.llm_counting import CountingLLMPort
    from job_automation.tailoring.application.service import TailoringService
    from tests.support.tailoring_fakes import _Scripted

    data = json.loads(json.dumps(_CASE["candidate"]))
    for n in range(3):
        data["employment"].append({
            "employment_id": f"emp-x{n}", "company": f"Co{n}",
            "positions": [{"position_id": f"pos-x{n}", "title": "Developer", "start_date": f"202{n}-01",
                           "end_date": f"202{n}-12", "is_current": False, "highlights": ["Wrote internal tools"]}],
        })  # fmt: skip
    data["employment"].append({
        "employment_id": "emp-old", "company": "OldCo",
        "positions": [{"position_id": "pos-old", "title": "Web Developer", "start_date": "2010-01",
                       "end_date": "2010-12", "is_current": False,
                       "highlights": ["Built landing pages in HTML5 with Docker"]}],
    })  # fmt: skip
    candidate = build_candidate(data)
    llm = CountingLLMPort(_Scripted(_with_letter(letter)), record_requests=True)
    service = TailoringService(
        port=LLMTailoringWriter(llm), repository=FileDocumentRepository(tmp_path / "data"),
        candidate=lambda: candidate, today=lambda: _DAY,
    )  # fmt: skip
    return service, llm


def test_letter_keeps_true_unselected_skill(tmp_path: Path) -> None:
    """S29-04"""
    service, llm = _five_position_service(tmp_path, "I build APIs in Python.\n\nI also build pages in HTML5.")
    pair = asyncio.run(service.tailor(_job(" HTML5 is a plus.", ("HTML5",)), "advance"))
    assert pair is not None
    user = str(next(m.content for m in llm.recorded_requests[0].messages if m.role == "user"))
    assert "HTML5" not in user.split("<facts>")[1]
    assert "HTML5" in pair.letter.text and "unsupported_tech" not in pair.letter.flags


def test_letter_drops_tool_absent_from_profile(tmp_path: Path) -> None:
    """S29-04"""
    service, _ = _five_position_service(tmp_path, "I build APIs in Python.\n\nI also run Kubernetes clusters daily.")
    pair = asyncio.run(service.tailor(_job(" Kubernetes is a plus.", ("Kubernetes",)), "advance"))
    assert pair is not None
    assert "Kubernetes" not in pair.letter.text and "unsupported_tech" in pair.letter.flags


def test_tailoring_version_v4_and_digest_follows(tmp_path: Path) -> None:
    """S29-06"""
    from job_automation.tailoring.domain import documents

    assert TAILORING_VERSION == documents.TAILORING_VERSION == "tailoring-draft-v4"
    assert service_module._DIGEST_VERSION is TAILORING_VERSION
    service, _ = _service(tmp_path, _payload(_FACT))
    request, payload = service._input(build_job("job-0", _CASE["job"]))
    assert request.job_id == "job-0" and payload.startswith("tailoring-draft-v4|")


def test_prompts_doc_has_v4_row() -> None:
    """S29-06: docs/prompts.md carries the v4 section with before/after metrics."""
    prompts_md = Path(__file__).resolve().parents[3] / "docs" / "prompts.md"
    text = prompts_md.read_text(encoding="utf-8")
    assert "## tailoring-draft-v4" in text
    assert f"Version: {TAILORING_VERSION}" in text
    section = text.split("## tailoring-draft-v4", 1)[1].split("\n## ", 1)[0]
    assert "before" in section.lower() and "after" in section.lower()
