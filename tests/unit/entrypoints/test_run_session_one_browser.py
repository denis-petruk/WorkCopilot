"""A run opens each posting's form in the one persistent browser profile, which holds one Chrome at a time."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import cast

from job_automation.entrypoints._run_driver import BrowserRunSession
from job_automation.forms.ports import PagePort


class _Profile:
    """A fake persistent profile: a second launch while one is open fails like Chrome's ProcessSingleton."""

    def __init__(self) -> None:
        self.open: str | None = None
        self.closed: list[str] = []

    @asynccontextmanager
    async def launch(self, key: str, url: str) -> AsyncIterator[PagePort]:
        if self.open is not None:
            raise RuntimeError("profile already in use")
        self.open = key
        try:
            yield cast(PagePort, object())
        finally:
            self.open = None
            self.closed.append(key)


def test_next_posting_closes_the_previous_window_before_launching() -> None:
    profile = _Profile()
    session = BrowserRunSession(profile.launch)

    async def scenario() -> None:
        first = await session._open("posting-3", "https://example.test/3")
        assert session.page("posting-3") is first
        second = await session._open("posting-2", "https://example.test/2")
        assert profile.closed == ["posting-3"]
        assert session.page("posting-3") is None
        assert session.page("posting-2") is second
        await session.aclose()
        assert profile.closed == ["posting-3", "posting-2"]
        assert profile.open is None

    asyncio.run(scenario())


def test_reopening_the_same_posting_keeps_its_window() -> None:
    profile = _Profile()
    loop = asyncio.new_event_loop()
    runner = threading.Thread(target=loop.run_forever, daemon=True)
    runner.start()
    session = BrowserRunSession(profile.launch, loop=loop)
    try:
        page = session.open_page("posting-3", "https://example.test/3")
        assert session.open_page("posting-3", "https://example.test/3") is page
        assert profile.closed == []
        asyncio.run_coroutine_threadsafe(session.aclose(), loop).result()
        assert profile.closed == ["posting-3"]
    finally:
        loop.call_soon_threadsafe(loop.stop)
        runner.join()
        loop.close()
