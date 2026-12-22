"""The owner is told, on the page and in the terminal, which fields to fill before clicking Submit."""

from __future__ import annotations

import asyncio
import threading
from typing import Any

import pytest

from job_automation.entrypoints import _auto
from job_automation.entrypoints._prompts import RunEvent
from job_automation.entrypoints._web_run import RunController, WebPrompts
from job_automation.forms.application.service import FillStep, FormCursor
from tests.support.sample_data import build_job, make_pair

_LINE = "Please complete these yourself in Chrome: Location (City), Start date."


class _Inner:
    async def fill(self, *args: Any, **kwargs: Any) -> FillStep:
        return FillStep("review", FormCursor("j", 0, (), "review", None), manual=("Location (City)", "Start date"))


def test_the_list_is_said_and_shown_on_the_handoff(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[RunEvent] = []
    owner = _auto._Owner(prompts=None, on_event=events.append, stop=threading.Event())  # type: ignore[arg-type]  # unused
    job = build_job("j", {"title": "Engineer", "company": "Example Corp", "description": "x", "terms": ["Python"]})
    steps = _auto._FormSteps(_Inner(), owner)
    asyncio.run(steps.fill(None, job, make_pair("j"), None, resume_path="r.pdf"))  # type: ignore[arg-type]  # fake
    assert _LINE in [event.text for event in events]

    async def seen(self: WebPrompts, data: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
        return data

    monkeypatch.setattr(WebPrompts, "_wait", seen)
    run = RunController()
    for event in events:
        run.on_event(event)
    card: Any = asyncio.run(run.prompts.handoff("j", lambda: False))
    assert card["complete"] == ["Location (City)", "Start date"]

    run.on_event(RunEvent("form", "Filling the next form.", job_key="k", company="Other"))
    card = asyncio.run(run.prompts.handoff("k", lambda: False))
    assert card["complete"] == []
