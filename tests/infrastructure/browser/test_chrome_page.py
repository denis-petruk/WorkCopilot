"""ChromePage: submit/code reads, launch cleanup, channel and snapshot escaping."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from job_automation.forms.ports import PageError
from job_automation.infrastructure.browser import chrome_page
from job_automation.infrastructure.browser.chrome_page import ChromePage


class _Loc:
    def __init__(self, page: _FakePage) -> None:
        self.page, self.first = page, self

    async def fill(self, value: str) -> None:
        self.page.filled.append(value)

    async def click(self) -> None:
        self.page.body, self.page.inputs = self.page.after

    async def count(self) -> int:
        return self.page.inputs

    async def all(self) -> list[_Loc]:
        return [self] * self.page.inputs

    async def is_visible(self) -> bool:
        return True

    async def wait_for(self, timeout: float) -> None:
        if self.page.error is not None:
            raise self.page.error


class _FakePage:
    def __init__(self, after: tuple[str, int] = ("", 0), error: Exception | None = None) -> None:
        self.body, self.inputs, self.after, self.error, self.filled = "Enter code", 1, after, error, list[str]()

    def locator(self, _: str) -> _Loc:
        return _Loc(self)

    def get_by_role(self, *_: Any, **__: Any) -> _Loc:
        return _Loc(self)

    def get_by_text(self, _: Any) -> _Loc:
        return _Loc(self)

    async def wait_for_load_state(self, _: str, **__: Any) -> None:
        return None

    async def inner_text(self, _: str) -> str:
        return self.body


def _page(fake: _FakePage) -> ChromePage:
    return ChromePage(fake)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("after", "ok"),
    [(("That code is invalid. Try again.", 0), False), (("Enter the code we sent", 1), False),
     (("Welcome! Your email is verified.", 0), True)],
)  # fmt: skip
def test_enter_code_reads_the_page_after_submit(after: tuple[str, int], ok: bool) -> None:
    """S09-02"""
    fake = _FakePage(after)
    assert asyncio.run(_page(fake).enter_code("482913")) is ok and fake.filled == ["482913"]


def test_submitted_false_only_on_timeout() -> None:
    """S09-06"""
    from patchright.async_api import Error, TimeoutError  # noqa: PLC0415

    assert asyncio.run(_page(_FakePage(error=TimeoutError("no text"))).submitted()) is False
    assert asyncio.run(_page(_FakePage()).submitted()) is True
    with pytest.raises(PageError):  # CR1-3: a closed page is a typed PageError
        asyncio.run(_page(_FakePage(error=Error("Target page, context or browser has been closed"))).submitted())


def test_launch_closes_context_and_runtime_when_navigation_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """S09-10"""
    events: list[str] = []
    launch_kwargs: dict[str, Any] = {}

    class _Tab:
        async def goto(self, _: str, **__: Any) -> None:
            raise RuntimeError("net::ERR_NAME_NOT_RESOLVED")

    class _Context:
        pages = [_Tab()]

        async def close(self) -> None:
            events.append("context")

    class _Runtime:
        async def start(self) -> _Runtime:
            self.chromium = SimpleNamespace(launch_persistent_context=self._launch)
            return self

        async def _launch(self, *_: Any, **kwargs: Any) -> _Context:
            launch_kwargs.update(kwargs)
            return _Context()

        async def stop(self) -> None:
            events.append("runtime")

    monkeypatch.setattr(chrome_page, "start_runtime", _Runtime)
    with pytest.raises(RuntimeError):
        asyncio.run(ChromePage.launch("https://jobs.example.test", Path("profile")))
    expected_kwargs = {"headless": False, "channel": "chrome", "no_viewport": True}
    assert events == ["context", "runtime"] and launch_kwargs == expected_kwargs


def test_chrome_page_launch_uses_chrome_channel_no_viewport(monkeypatch: pytest.MonkeyPatch) -> None:
    """PR-04"""
    seen: dict[str, Any] = {}
    visited: list[str] = []

    class _Tab:
        async def goto(self, url: str, **_: Any) -> None:
            visited.append(url)

    class _Context:
        pages = [_Tab()]

    class _Runtime:
        async def start(self) -> _Runtime:
            self.chromium = SimpleNamespace(launch_persistent_context=self._launch)
            return self

        async def _launch(self, *args: Any, **kwargs: Any) -> _Context:
            seen.update(args=args, kwargs=kwargs)
            return _Context()

    monkeypatch.setattr(chrome_page, "start_runtime", _Runtime)
    asyncio.run(ChromePage.launch("https://jobs.example.test", Path("profile")))
    assert seen["args"] == (str(Path("profile")),)
    assert seen["kwargs"] == {"headless": False, "channel": "chrome", "no_viewport": True}
    assert visited == ["https://jobs.example.test"]


def test_snapshot_escapes_ids_and_fills_radio_buttons() -> None:
    """S09-10: a real headless Chrome on inline HTML; skipped when no browser is installed."""
    from patchright.async_api import Error  # noqa: PLC0415
    from patchright.async_api import async_playwright as start_runtime  # noqa: PLC0415

    async def scenario() -> tuple[list[tuple[str, str]], bool]:
        async with start_runtime() as runtime:
            try:
                browser = await runtime.chromium.launch(channel="chrome")
            except Error:
                pytest.skip("Chrome is not installed")
            tab = await browser.new_page()
            await tab.set_content(
                '<label for=\'q"1\'>Phone</label><input id=\'q"1\' type="text">'
                '<label for="r1">Remote</label><input id="r1" name="mode" type="radio">'
            )
            page = ChromePage(tab)
            fields = (await page.snapshot()).fields
            await page.fill(fields[1].id, "true")
            checked = await tab.locator("#r1").is_checked()
            await browser.close()
            return [(f.label, f.kind) for f in fields], checked

    assert asyncio.run(scenario()) == ([("Phone", "text"), ("Remote", "checkbox")], True)
