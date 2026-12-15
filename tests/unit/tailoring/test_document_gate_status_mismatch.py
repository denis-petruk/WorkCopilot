"""Sentence-scoped status_mismatch through TailoringService.gated (stage 35 S3, D10)."""

from __future__ import annotations

import asyncio
from pathlib import Path

from tests.support.gate_fakes import expected_degree_draft, gate_service
from tests.support.tailoring_fakes import _job

_EXPECTED = (
    "I study toward an MSc in Computer Science (expected 2027-06). Completed coursework: algorithms and databases."
)
_CLAIM = "I graduated with an MSc in Computer Science."


def test_expected_degree_not_status_mismatch(tmp_path: Path) -> None:
    """S35-03 happy: an expected degree with an expected marker and generic coursework passes."""
    service, llm = gate_service(tmp_path, expected_degree_draft(_EXPECTED), msc=True)
    result = asyncio.run(service.gated(_job()))
    assert "status_mismatch" not in result.letter_flags and "status_mismatch" not in result.resume_flags
    assert result.outcome == "passed" and llm.dispatched_calls == 1


def test_completed_claim_on_expected_degree_flags(tmp_path: Path) -> None:
    """S35-03 failure: a completion claim on the expected degree survives one revision and parks."""
    service, llm = gate_service(
        tmp_path, expected_degree_draft(_CLAIM), expected_degree_draft(_CLAIM), msc=True
    )
    result = asyncio.run(service.gated(_job()))
    assert result.outcome == "parked" and "status_mismatch" in result.hard
    assert result.gate_calls == 1 and llm.dispatched_calls == 2


def test_hold_claim_on_expected_degree_flags(tmp_path: Path) -> None:
    """S35-03 failure: "I hold a Bachelor's"-style claim without a marker flags."""
    claim = "I hold an MSc degree."
    service, _ = gate_service(tmp_path, expected_degree_draft(claim), expected_degree_draft(claim), msc=True)
    result = asyncio.run(service.gated(_job()))
    assert result.outcome == "parked" and "status_mismatch" in result.hard
