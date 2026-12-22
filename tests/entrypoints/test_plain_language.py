"""The owner reads sentences, never the app's internal codes, and no progress line twice."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest

from job_automation.entrypoints import _job_search
from job_automation.forms.domain.fill import question_text
from job_automation.tailoring.domain.documents import HARD_FLAGS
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


def test_a_question_is_shown_without_the_choice_list_or_the_required_mark() -> None:
    assert question_text("Can you start in May? * — choose one: Yes / No") == "Can you start in May?"


def test_the_terminal_run_review_does_not_ask_for_text_nobody_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    prompts: list[str] = []

    def ask(prompt: str) -> str:
        prompts.append(prompt)
        return "r"

    monkeypatch.setattr(_job_search, "_ask", ask)
    decision = asyncio.run(_job_search._terminal_review(make_pair("job")))

    assert (decision.action, decision.kind, len(prompts)) == ("revise", "resume", 1)
