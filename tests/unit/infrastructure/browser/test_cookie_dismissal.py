"""Synthetic cookie banner behavior (S41-05, S41-05b, S41-06b)."""

import asyncio
import re
from typing import Any, cast

import pytest
from patchright.async_api import Page

from job_automation.infrastructure.browser.chrome_page import ChromePage


class Button:
    def __init__(self, page: Any) -> None:
        self.page = page

    async def is_visible(self) -> bool:
        return True

    async def click(self, *, timeout: int) -> None:
        self.page.events.append("click")
        if not self.page.survives:
            self.page.banner = False


class Locator:
    def __init__(self, items: list[Any]) -> None:
        self.items = items

    async def all(self) -> list[Any]:
        return self.items


class Banner:
    def __init__(self, page: Any) -> None:
        self.page = page

    async def is_visible(self) -> bool:
        return bool(self.page.banner)

    def get_by_role(self, role: str, *, name: re.Pattern[str]) -> Locator:
        return Locator([Button(self.page)] if name.fullmatch(self.page.label) else [])


class FakePage:
    def __init__(self, label: str = "", survives: bool = False) -> None:
        self.label, self.banner, self.survives = label, bool(label), survives
        self.events: list[str] = []

    def locator(self, selector: str) -> Locator:
        return Locator([Banner(self)] if self.banner else [])

    async def evaluate(self, script: str) -> dict[str, Any]:
        self.events.append("snapshot")
        return {"buttons": [], "fields": [], "frames": [], "markers": []}


_DISMISSED = ["snapshot", "click", "snapshot"]


@pytest.mark.parametrize(
    ("label", "survives", "events"),
    [
        ("Accept all", False, _DISMISSED),  # dismissed only after a read-only snapshot
        ("Got it", False, _DISMISSED),
        ("", False, ["snapshot"]),
        ("Accept", True, _DISMISSED),
    ],
)
def test_a_cookie_banner_is_dismissed_once_and_reported_when_it_survives(
    label: str, survives: bool, events: list[str]
) -> None:
    page = FakePage(label, survives)
    snap = asyncio.run(ChromePage(cast(Page, page)).snapshot())
    assert page.events == events and snap.cookie_banner_survived is survives
