"""S30-05: document review explains the new document-gate flags and never blocks approval (D16)."""

from __future__ import annotations

import asyncio

import pytest

from job_automation.entrypoints import _job_search
from job_automation.tailoring.domain.documents import HARD_FLAGS, Document, DocumentPair

NEW_FLAGS = ("project_attribution", "date_mismatch", "gap_admission", "letter_resume_mismatch")


def _pair(resume_flags: tuple[str, ...] = (), letter_flags: tuple[str, ...] = ()) -> DocumentPair:
    return DocumentPair(
        job_id="job-1",
        resume=Document(kind="resume", revision=1, text="RESUME BODY", flags=resume_flags),
        letter=Document(kind="letter", revision=1, text="LETTER BODY", flags=letter_flags),
    )


def test_flag_hints_cover_new_flags() -> None:
    for code in NEW_FLAGS:
        hint = _job_search.FLAG_HINTS.get(code)
        assert hint, f"missing FLAG_HINTS entry for {code}"
        assert hint.strip()
        lines = _job_search.review_warnings(_pair(letter_flags=(code,)))
        assert len(lines) == 1
        assert lines[0].endswith(hint)


def test_flag_hints_cover_hard_flags() -> None:
    missing = sorted(code for code in HARD_FLAGS if not _job_search.FLAG_HINTS.get(code))
    assert missing == []


def test_review_approval_allowed_with_new_flags(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pair = _pair(resume_flags=("date_mismatch",), letter_flags=NEW_FLAGS)
    answers = ["a"]
    monkeypatch.setattr("builtins.input", lambda prompt="": answers.pop(0))

    decision = asyncio.run(_job_search._terminal_review(pair))

    assert decision.action == "approve"
    out = capsys.readouterr().out
    for code in NEW_FLAGS:
        assert code in out
