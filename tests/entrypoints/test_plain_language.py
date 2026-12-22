"""The owner reads sentences, never the app's internal codes, and no progress line twice."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest

from job_automation.entrypoints import _job_search
from job_automation.entrypoints._auto import TerminalPrompts
from job_automation.tailoring.domain.documents import HARD_FLAGS, Document, DocumentPair
from tests.support.sample_data import make_pair

_SOURCE = Path(_job_search.__file__).parents[1] / "tailoring"


def _codes() -> set[str]:
    text = "".join(path.read_text(encoding="utf-8") for path in _SOURCE.rglob("*.py"))
    appended = set(re.findall(r'flags(?:\.append|\.add)\("(\w+)"', text))
    started = set(re.findall(r'flags: list\[str\] = \["(\w+)"\]', text))
    return appended | started | HARD_FLAGS | {"fallback_master_resume", "fallback_no_letter"}


def test_every_review_warning_has_a_plain_sentence() -> None:
    assert not {code for code in _codes() if code not in _job_search.FLAG_HINTS}


def test_the_terminal_shows_the_sentence_and_not_the_code() -> None:
    pair = make_pair("job")
    flagged = pair.resume.model_copy(update={"flags": ("unsupported_number", "a_code_without_a_sentence")})
    lines = _job_search.review_warnings(pair.model_copy(update={"resume": flagged}))
    assert lines and not any("_" in line for line in lines)


@pytest.mark.parametrize(("code", "said"), [
    ("MISSING:Desired salary", "waiting for your answer: Desired salary"),
    ("CAPTCHA", "a CAPTCHA was not completed"),
    ("SUBMIT_UNCONFIRMED", "it may already be submitted: check your email before trying again"),
    ("form:field_missing", "the form could not be completed"),
])  # fmt: skip
def test_parked_reasons_are_said_in_words(code: str, said: str) -> None:
    assert _job_search.plain_reason(code) == said


SAME = "came out the same"


def _rewritten(letter: str, revision: int) -> DocumentPair:
    return DocumentPair(
        job_id="job-1", resume=Document(kind="resume", revision=1, text="resume", flags=()),
        letter=Document(kind="letter", revision=revision, text=letter, flags=()),
    )  # fmt: skip


@pytest.mark.parametrize(("second", "said"), [("Dear team.", True), ("Hello team.", False)])
def test_an_unchanged_rewrite_is_said(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], second: str, said: bool
) -> None:
    answers = iter(("l", "a"))
    monkeypatch.setattr(_job_search, "_ask", lambda prompt: next(answers))
    prompts = TerminalPrompts()
    asyncio.run(prompts.review(_rewritten("Dear team.", 1)))
    capsys.readouterr()
    asyncio.run(prompts.review(_rewritten(second, 2)))
    assert (SAME in capsys.readouterr().out) is said


@pytest.mark.parametrize(("typed", "action", "kind"), [(["x", "r"], "revise", "resume"), (["a"], "approve", None)])
def test_the_terminal_run_review_waits_for_a_known_choice(
    monkeypatch: pytest.MonkeyPatch, typed: list[str], action: str, kind: str | None
) -> None:
    answers = iter(typed)
    monkeypatch.setattr(_job_search, "_ask", lambda prompt: next(answers))
    decision = asyncio.run(_job_search._terminal_review(make_pair("job")))
    assert decision.action == action and (decision.kind == kind or kind is None) and next(answers, None) is None
