"""Document flags are shown to the operator before the approve/revise prompt (BP-03)."""

from __future__ import annotations

import asyncio

import pytest

from job_automation import job_search_cli
from job_automation.tailoring.documents import Document, DocumentPair


def _pair(resume_flags: tuple[str, ...] = (), letter_flags: tuple[str, ...] = ()) -> DocumentPair:
    return DocumentPair(
        job_id="job-1",
        resume=Document(kind="resume", revision=1, text="RESUME BODY", flags=resume_flags),
        letter=Document(kind="letter", revision=1, text="LETTER BODY", flags=letter_flags),
    )


def _review(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    pair: DocumentPair,
    answers: list[str],
) -> tuple[str, list[str], str]:
    """Run the terminal review with scripted input; return (action, stdout seen before each prompt, all stdout)."""
    before_prompts: list[str] = []
    written: list[str] = []

    def fake_input(prompt: str = "") -> str:
        chunk = capsys.readouterr().out
        written.append(chunk)
        before_prompts.append("".join(written))
        return answers.pop(0)

    monkeypatch.setattr("builtins.input", fake_input)
    decision = asyncio.run(job_search_cli._terminal_review(pair))
    written.append(capsys.readouterr().out)
    return decision.action, before_prompts, "".join(written)


def test_bp03_review_lists_flags_before_prompt(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    codes = ("unsupported_number", "banned_phrase", "letter_length")
    pair = _pair(resume_flags=("unsupported_number", "banned_phrase"), letter_flags=("letter_length",))

    action, before_prompts, _ = _review(monkeypatch, capsys, pair, ["a"])

    assert action == "approve"
    assert len(before_prompts) == 1
    for code in codes:
        assert code in before_prompts[0]
        assert job_search_cli.FLAG_HINTS[code] in before_prompts[0]


def test_bp03_no_flags_no_warning_lines(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert job_search_cli.review_warnings(_pair()) == ()

    action, _, out = _review(monkeypatch, capsys, _pair(), ["a"])

    assert action == "approve"
    for hint in job_search_cli.FLAG_HINTS.values():
        assert hint not in out


def test_bp03_unknown_flag_printed_raw(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pair = _pair(resume_flags=("x_unknown",))
    lines = job_search_cli.review_warnings(pair)
    assert len(lines) == 1
    assert "x_unknown" in lines[0]

    _, _, out = _review(monkeypatch, capsys, pair, ["a"])

    assert "x_unknown" in out


def test_bp03_flags_do_not_block_approve(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pair = _pair(resume_flags=("resume_over_one_page",), letter_flags=("unsupported_employer",))

    action, before_prompts, out = _review(monkeypatch, capsys, pair, ["a"])

    assert action == "approve"
    assert len(before_prompts) == 1
    assert "resume_over_one_page" in out


def test_bp03_resume_flag_hint_is_not_letter_specific() -> None:
    lines = job_search_cli.review_warnings(_pair(resume_flags=("unsupported_number", "unsupported_tech")))
    assert len(lines) == 2
    for line in lines:
        assert line.startswith("  ! resume: ")
        assert "letter sentences" not in line


def test_bp03_stage20_codes_print_hints() -> None:
    codes = ("unsupported_tech", "status_mismatch", "letter_shape", "bullet_dropped", "position_fallback")
    lines = job_search_cli.review_warnings(_pair(resume_flags=codes))
    assert len(lines) == 5
    for code, line in zip(codes, lines, strict=True):
        assert code in line and line.rstrip().endswith(job_search_cli.FLAG_HINTS[code])
        assert line != f"  ! resume: {code}"
