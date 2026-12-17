"""Synthetic cookie banner behavior (S41-05, S41-05b, S41-06b)."""

import asyncio
import re
from typing import Any, cast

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


def test_cookie_banner_dismissed_after_read_only_snapshot() -> None:
    page = FakePage("Accept all")
    snap = asyncio.run(ChromePage(cast(Page, page)).snapshot())
    assert page.events == ["snapshot", "click", "snapshot"]
    assert not snap.cookie_banner_survived


def test_cookie_got_it_dismissed() -> None:
    page = FakePage("Got it")
    assert not asyncio.run(ChromePage(cast(Page, page)).snapshot()).cookie_banner_survived
    assert page.events == ["snapshot", "click", "snapshot"]


def test_cookie_no_banner_noop() -> None:
    page = FakePage()
    assert not asyncio.run(ChromePage(cast(Page, page)).snapshot()).cookie_banner_survived
    assert page.events == ["snapshot"]


def test_surviving_banner_sets_cookie_banner_survived() -> None:
    page = FakePage("Accept", survives=True)
    assert asyncio.run(ChromePage(cast(Page, page)).snapshot()).cookie_banner_survived
    assert page.events == ["snapshot", "click", "snapshot"]
