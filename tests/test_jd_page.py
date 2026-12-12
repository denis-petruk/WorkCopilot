"""Headless JD page adapter with a fake Playwright launcher (no browser, no network)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from playwright.async_api import Error as PlaywrightError

from job_automation.infrastructure.browser.jd_page import PlaywrightJDPage
from job_automation.shared.errors import DomainError


class _Page:
    def __init__(self, fail: bool) -> None:
        self.fail, self.url = fail, ""
        self.goto_kwargs: dict[str, object] = {}

    async def goto(self, url: str, **kwargs: object) -> Any:
        self.goto_kwargs = kwargs
        if self.fail:
            raise PlaywrightError("net::ERR_NAME_NOT_RESOLVED")
        self.url = url + "#final"
        return type("Response", (), {"status": 200})()

    async def evaluate(self, script: str) -> dict[str, object]:
        del script
        return {
            "markers": ["cf-turnstile"],
            "frames": [],
            "password": True,
            "blocks": ["Article text", "Main text", "Body text"],
        }


class _Closable:
    def __init__(self, page: _Page) -> None:
        self.page, self.closed = page, False

    async def new_context(self) -> _Closable:
        return self

    async def new_page(self) -> _Page:
        return self.page

    async def close(self) -> None:
        self.closed = True


class _Launcher:
    def __init__(self, fail: bool = False) -> None:
        self.context = _Closable(_Page(fail))
        self.launch_kwargs: dict[str, object] = {}
        self.chromium = self

    async def launch(self, **kwargs: object) -> _Closable:
        self.launch_kwargs = kwargs
        return self.context

    async def __aenter__(self) -> _Launcher:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    def __call__(self) -> _Launcher:
        return self


def test_read_is_headless_and_collects_blocks_in_tag_order() -> None:  # S11-03
    launcher = _Launcher()
    read = asyncio.run(PlaywrightJDPage(launcher=launcher).read("https://jobs.example.test/1"))
    assert launcher.launch_kwargs == {"headless": True}
    assert launcher.context.page.goto_kwargs == {"wait_until": "domcontentloaded", "timeout": 30_000}
    assert read.status == 200 and read.final_url == "https://jobs.example.test/1#final"
    assert (read.challenge, read.password_field) == (True, True)
    assert read.blocks == ("Article text", "Main text", "Body text")
    assert launcher.context.closed


def test_navigation_error_reads_as_status_zero_and_closes() -> None:  # S11-04
    launcher = _Launcher(fail=True)
    read = asyncio.run(PlaywrightJDPage(launcher=launcher).read("https://jobs.example.test/dead"))
    assert (read.status, read.blocks) == (0, ())
    assert launcher.context.closed


def test_launch_error_stops_the_run_with_a_code() -> None:  # S11-04
    class _Broken(_Launcher):
        async def launch(self, **kwargs: object) -> _Closable:
            raise PlaywrightError("browser executable missing")

    with pytest.raises(DomainError, match="browser:launch_failed"):
        asyncio.run(PlaywrightJDPage(launcher=_Broken()).read("https://jobs.example.test/1"))
