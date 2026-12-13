"""Letter and credential rules enforced by the tailoring service."""

from __future__ import annotations

import asyncio
from datetime import date
from pathlib import Path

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
