"""TailoringService.gated: one targeted revision on hard flags, park on survivors (A10-R30, stage 30)."""

from __future__ import annotations

import asyncio
from typing import Any

from tests.support.gate_fakes import (
    RAISING,
    clean_draft,
    clean_resume_revision,
    clean_revision,
    flagged_revision,
    gap_letter_draft,
    gate_service,
    letter,
    long_letter_draft,
    resume_hard_draft,
    soft_draft,
)
from tests.support.tailoring_fakes import _job


def _user_text(request: Any) -> str:
    return "\n".join(str(m.content) for m in request.messages if m.role == "user")


def test_gated_clean_draft_passed_one_call(tmp_path: Any) -> None:
    """S30-04 happy"""
    service, llm = gate_service(tmp_path, clean_draft())
    result = asyncio.run(service.gated(_job()))
    assert result.outcome == "passed" and result.gate_calls == 0 and result.hard == ()
    assert llm.dispatched_calls == 1 and result.raw is not None and result.raw.revision is None


def test_gated_letter_hard_revises_letter_once(tmp_path: Any) -> None:
    """S30-04: the feedback names letter_length"""
    service, llm = gate_service(tmp_path, long_letter_draft(), clean_revision())
    result = asyncio.run(service.gated(_job()))
    assert result.outcome == "revised" and result.gate_calls == 1 and result.hard == ()
    assert llm.dispatched_calls == 2 and "letter_length" in _user_text(llm.recorded_requests[1])
    assert result.pair.letter.revision == 2 and result.pair.resume.revision == 1
    assert "letter_length" not in result.letter_flags


def test_gated_resume_target_when_only_resume_hard(tmp_path: Any) -> None:
    """D6"""
    service, llm = gate_service(tmp_path, resume_hard_draft(), clean_resume_revision())
    result = asyncio.run(service.gated(_job()))
    assert result.outcome == "revised" and llm.dispatched_calls == 2
    assert "unsupported_employer" in _user_text(llm.recorded_requests[1])
    assert result.pair.resume.revision == 2 and result.pair.letter.revision == 1
    assert "unsupported_employer" not in result.resume_flags


def test_gated_still_flagged_parks_two_calls(tmp_path: Any) -> None:
    """S30-04 failure"""
    service, llm = gate_service(tmp_path, gap_letter_draft(), flagged_revision())
    result = asyncio.run(service.gated(_job()))
    assert result.outcome == "parked" and result.hard == ("gap_admission",)
    assert result.gate_calls == 1 and llm.dispatched_calls == 2


def test_gated_revise_error_parks(tmp_path: Any) -> None:
    """D14"""
    service, llm = gate_service(tmp_path, long_letter_draft(), RAISING)
    result = asyncio.run(service.gated(_job()))
    assert result.outcome == "parked" and result.hard == ("letter_length",) and result.gate_calls == 1
    assert result.pair.letter.revision == 1 and result.raw is not None and result.raw.revision is None


def test_gated_cache_hit_zero_calls(tmp_path: Any) -> None:
    """D13"""
    service, llm = gate_service(tmp_path, clean_draft())
    asyncio.run(service.gated(_job()))
    again = asyncio.run(service.gated(_job()))
    assert llm.dispatched_calls == 1 and again.gate_calls == 0 and again.raw is None
    assert again.outcome == "passed"


def test_gated_no_auto_revision_when_already_revised(tmp_path: Any) -> None:
    """PD2"""
    service, llm = gate_service(tmp_path, gap_letter_draft(), flagged_revision())
    first = asyncio.run(service.gated(_job()))
    calls = llm.dispatched_calls
    second = asyncio.run(service.gated(_job()))
    assert first.outcome == "parked" and second.outcome == "parked"
    assert llm.dispatched_calls == calls and second.gate_calls == 0 and second.hard == ("gap_admission",)


def test_gated_raw_holds_unmodified_draft_and_drops(tmp_path: Any) -> None:
    """S30-06"""
    draft = gap_letter_draft()
    service, _ = gate_service(tmp_path, draft, clean_revision())
    result = asyncio.run(service.gated(_job()))
    raw = result.raw
    assert raw is not None
    assert raw.draft["letter"] == draft["letter"] and raw.draft["resume"]["summary"] == "Backend developer."  # type: ignore[index]
    assert raw.revision is not None and raw.revision["letter"] == letter()
    reasons = {d.reason for d in raw.bullet_drops}
    assert "bullet_dropped" in reasons and reasons <= {"bullet_dropped", "position_fallback"}


def test_gated_raw_counts_every_dropped_bullet(tmp_path: Any) -> None:
    """R2-02: three unsupported bullets are three drops, not one (flags are deduplicated, the audit is not)."""
    draft = clean_draft()
    draft["resume"]["positions"][0]["bullets"] = [{"fact_id": f"nope-{i}", "text": f"Invented {i}"} for i in range(3)]
    service, _ = gate_service(tmp_path, draft)
    raw = asyncio.run(service.gated(_job())).raw
    assert raw is not None
    assert [d.reason for d in raw.bullet_drops].count("bullet_dropped") == 3
    assert [d.reason for d in raw.bullet_drops] == ["bullet_dropped"] * 3 + ["position_fallback"] * 2
    assert [d.index for d in raw.bullet_drops] == [0, 1, 2, 3, 4]


def test_gated_soft_only_passed(tmp_path: Any) -> None:
    """S30-07"""
    service, llm = gate_service(tmp_path, soft_draft())
    result = asyncio.run(service.gated(_job()))
    assert "banned_phrase" in result.letter_flags and result.hard == ()
    assert result.outcome == "passed" and result.gate_calls == 0 and llm.dispatched_calls == 1
