"""At the terminal a rewrite that changed nothing is said out loud, not shown as if it were new."""

from __future__ import annotations

import asyncio

import pytest

from job_automation.entrypoints import _job_search
from job_automation.entrypoints._auto import TerminalPrompts
from job_automation.tailoring.domain.documents import Document, DocumentPair

SAME = "came out the same"


def _pair(letter: str, revision: int) -> DocumentPair:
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
    asyncio.run(prompts.review(_pair("Dear team.", 1)))
    capsys.readouterr()
    asyncio.run(prompts.review(_pair(second, 2)))
    assert (SAME in capsys.readouterr().out) is said
