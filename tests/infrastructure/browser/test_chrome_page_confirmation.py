"""Submitted means something changed after the click: a confirmation URL or confirmation text (synthetic)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from job_automation.infrastructure.browser import chrome_page

_FORM = "Thank you for your interest in Example Corp\nSubmit application"
_URL = "https://jobs.example.test/jobs/1"


class _Tab:
    def __init__(self, url: str, text: str) -> None:
        self.url, self.text, self.after = _URL, _FORM, (url, text)
        self.first = self

    async def inner_text(self, _: str) -> str:
        return self.text

    def get_by_role(self, *_: Any, **__: Any) -> _Tab:
        return self

    async def click(self) -> None:
        self.url, self.text = self.after


@pytest.fixture(autouse=True)
def _short_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chrome_page, "_CONFIRM_TIMEOUT_S", 0.05)


@pytest.mark.parametrize(
    ("url", "text", "confirmed"),
    [
        (_URL, _FORM, False),  # the same "thank you" that was there before the click
        (_URL, "Thank you for applying.", True),
        (_URL, f"{_FORM}\nYour application has been received", True),
        (f"{_URL}/confirmation", "Done", True),
        ("https://jobs.example.test/login", "Sign in", False),
    ],
)
def test_submitted_needs_a_confirmation_that_is_new(url: str, text: str, confirmed: bool) -> None:
    async def go() -> bool:
        page = chrome_page.ChromePage(_Tab(url, text))  # type: ignore[arg-type]
        await page.submit()
        return await page.submitted()

    assert asyncio.run(go()) is confirmed


def test_a_human_click_is_seen_after_arming_and_never_without() -> None:
    async def go() -> tuple[bool, bool]:
        tab = _Tab(f"{_URL}/confirmation", "Thank you for applying.")
        page = chrome_page.ChromePage(tab)  # type: ignore[arg-type]
        await tab.click()
        unarmed = await page.submitted()
        tab.url, tab.text = _URL, _FORM
        await page.arm_confirmation()
        await tab.click()
        return unarmed, await page.submitted()

    assert asyncio.run(go()) == (False, True)
