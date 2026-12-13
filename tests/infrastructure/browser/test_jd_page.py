"""Headless JD page adapter with a fake Patchright launcher (no browser, no network)."""

from __future__ import annotations

import asyncio

import pytest
from patchright.async_api import Error as BrowserError

from job_automation.infrastructure.browser.jd_page import ChromeJDPage
from job_automation.shared.errors import DomainError
from tests.support.jd_launcher import _Closable, _Launcher


def test_read_is_headless_and_collects_blocks_in_tag_order() -> None:  # S11-03
    launcher = _Launcher()
    read = asyncio.run(ChromeJDPage(launcher=launcher).read("https://jobs.example.test/1"))
    assert launcher.launch_kwargs == {"headless": True, "channel": "chrome"}
    assert launcher.context.page.goto_kwargs == {"wait_until": "domcontentloaded", "timeout": 30_000}
    assert read.status == 200 and read.final_url == "https://jobs.example.test/1#final"
    assert (read.challenge, read.password_field) == (True, True)
    assert read.blocks == ("Article text", "Main text", "Body text")
    assert launcher.context.closed


def test_navigation_error_reads_as_status_zero_and_closes() -> None:  # S11-04
    launcher = _Launcher(fail=True)
    read = asyncio.run(ChromeJDPage(launcher=launcher).read("https://jobs.example.test/dead"))
    assert (read.status, read.blocks) == (0, ())
    assert launcher.context.closed


def test_launch_error_stops_the_run_with_a_code() -> None:  # S11-04
    class _Broken(_Launcher):
        async def launch(self, **kwargs: object) -> _Closable:
            raise BrowserError("browser executable missing")

    with pytest.raises(DomainError, match="browser:launch_failed"):
        asyncio.run(ChromeJDPage(launcher=_Broken()).read("https://jobs.example.test/1"))
