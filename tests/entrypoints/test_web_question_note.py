"""The page says truthfully what happens to an answer: a certification is never saved (synthetic)."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable

import pytest

from job_automation.entrypoints._prompts import OwnerPrompts, RunEvent
from tests.support.web_rig import serving


@pytest.mark.parametrize(
    ("label", "scope", "note"),
    [
        ("I certify that the information is true. — choose one: yes / no", "Example Robotics",
         "Just for this application. It isn’t saved, so you’ll be asked again next time."),
        ("What salary do you expect?", "any employer",
         "It’s used whenever an employer asks this. You can change it in your saved answers."),
        ("Why this company?", "Example Robotics",
         "It’s only used for Example Robotics. You can change it in your saved answers."),
    ],
)  # fmt: skip
def test_the_note_under_a_question(monkeypatch: pytest.MonkeyPatch, label: str, scope: str, note: str) -> None:
    def run(
        settings: object, prompts: OwnerPrompts, on_event: Callable[[RunEvent], None], stop: threading.Event,
        *, title: str = "", location: str = "",
    ) -> int:
        asyncio.run(prompts.ask({"id": "q", "scope": scope, "label": label, "choices": []}))
        return 0

    with serving(monkeypatch, run) as page:
        page.server.run.start("", "")
        assert page.decision("ask")["note"] == note
