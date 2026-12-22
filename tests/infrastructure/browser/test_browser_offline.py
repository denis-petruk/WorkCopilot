"""Browser tests stay offline: whatever a test page embeds, Chrome cannot look it up."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest

from tests.support.offline_chrome import OFFLINE_ARGS


def test_a_test_browser_cannot_reach_an_outside_host() -> None:
    from patchright.async_api import Error  # noqa: PLC0415
    from patchright.async_api import async_playwright as start_runtime  # noqa: PLC0415

    async def go() -> None:
        async with start_runtime() as runtime:
            try:
                browser = await runtime.chromium.launch(channel="chrome", args=OFFLINE_ARGS)
            except Error:
                pytest.skip("Chrome is not installed")
            try:
                with pytest.raises(Error, match="ERR_NAME_NOT_RESOLVED"):
                    await (await browser.new_page()).goto("https://www.recaptcha.net/")
            finally:
                await browser.close()

    asyncio.run(go())


def test_every_test_browser_is_launched_offline() -> None:
    launches = [
        (path.name, line)
        for path in Path(__file__).parents[2].rglob("test_*.py")
        for line in path.read_text(encoding="utf-8").splitlines()
        if re.search(r"runtime\.chromium\.launch\(", line)
    ]
    assert launches and [name for name, line in launches if "args=OFFLINE_ARGS" not in line] == []
