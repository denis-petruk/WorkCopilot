"""ChromePage over fake tabs: value-free errors and what counts as submitted."""

from __future__ import annotations

import asyncio
import logging
import traceback
from pathlib import Path
from typing import Any

import pytest
from patchright.async_api import Error

from job_automation.forms.ports import PageError
from job_automation.infrastructure.browser import chrome_page
from job_automation.infrastructure.browser.chrome_page import ChromePage

_SECRET = "Syn-Secret-7Q!"


class _Loc:
    def __init__(self, page: _Page, fail: BaseException | None) -> None:
        self.page, self.fail, self.first = page, fail, self

    async def evaluate(self, _: str) -> str:
        return "input"

    async def fill(self, value: str) -> None:
        if self.fail is not None:
            raise self.fail
        self.page.filled.append(value)

    async def click(self) -> None:
        return None

    async def all(self) -> list[_Loc]:
        return [self]

    async def is_visible(self) -> bool:
        return True


class _Page:
    def __init__(self, fail: BaseException | None = None) -> None:
        self.fail, self.filled = fail, list[str]()

    def locator(self, _: str) -> _Loc:
        return _Loc(self, self.fail)

    async def inner_text(self, _: str) -> str:
        return ""


def _assert_clean(exc: PageError, caplog: pytest.LogCaptureFixture) -> None:
    rendered = str(exc) + "".join(traceback.format_exception(exc)) + caplog.text
    assert _SECRET not in rendered
    assert exc.__context__ is None and exc.__cause__ is None


def test_fill_error_hides_value(caplog: pytest.LogCaptureFixture) -> None:
    """FIX-R2-01"""
    page = ChromePage(_Page(Error(f'locator.fill("{_SECRET}") failed')))  # type: ignore[arg-type]
    with pytest.raises(PageError) as info:
        asyncio.run(page.fill("f3", _SECRET))
    assert (info.value.code, info.value.step, info.value.field_id) == ("browser_error", "fill", "f3")
    _assert_clean(info.value, caplog)


def test_fill_ok_unchanged(caplog: pytest.LogCaptureFixture) -> None:
    """FIX-R2-01"""
    caplog.set_level(logging.DEBUG)
    fake = _Page()
    asyncio.run(ChromePage(fake).fill("f1", "hello"))  # type: ignore[arg-type]
    assert fake.filled == ["hello"]


class _Boom(_Page):
    """A page whose text read and navigation raise a vendor error."""

    main_frame = None
    url = "https://x.test"

    def on(self, *_: Any) -> None:
        return None

    async def inner_text(self, _: str) -> str:
        raise Error("Target closed")

    async def goto(self, *_: Any, **__: Any) -> None:
        raise Error("goto https://x.test failed")


def test_every_browser_read_is_mapped() -> None:
    """CR1-3: a raw vendor Error never leaves the page adapter."""
    with pytest.raises(PageError) as info:
        asyncio.run(ChromePage(_Boom()).arm_confirmation())  # type: ignore[arg-type]
    assert info.value.step == "snapshot" and info.value.__context__ is None


def test_submitted_closed_page_is_page_error() -> None:
    with pytest.raises(PageError) as info:
        asyncio.run(ChromePage(_Boom()).submitted())  # type: ignore[arg-type]
    assert info.value.__context__ is None


def test_launch_goto_error_is_page_error(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Ctx:
        pages = [_Boom()]

        async def close(self) -> None:
            return None

    class _Chromium:
        async def launch_persistent_context(self, *_: Any, **__: Any) -> _Ctx:
            return _Ctx()

    class _Runtime:
        chromium = _Chromium()

        async def stop(self) -> None:
            return None

    class _Start:
        async def start(self) -> _Runtime:
            return _Runtime()

    monkeypatch.setattr(chrome_page, "start_runtime", lambda: _Start())
    with pytest.raises(PageError) as info:
        asyncio.run(ChromePage.launch("https://job-boards.greenhouse.io/x/jobs/1", Path("/tmp/p")))  # noqa: S108
    assert info.value.step == "navigate" and "x.test" not in str(info.value)


_FORM = "Thank you for your interest in Example Corp\nSubmit application"
_URL = "https://jobs.example.test/jobs/1"


class _Tab:
    def __init__(self, url: str, text: str) -> None:
        self.url, self.text, self.after = _URL, _FORM, (url, text)

    async def inner_text(self, _: str) -> str:
        return self.text

    async def click(self) -> None:
        self.url, self.text = self.after


@pytest.fixture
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
@pytest.mark.usefixtures("_short_wait")
def test_submitted_needs_a_confirmation_that_is_new(url: str, text: str, confirmed: bool) -> None:
    async def go() -> bool:
        tab = _Tab(url, text)
        page = chrome_page.ChromePage(tab)  # type: ignore[arg-type]
        await page.arm_confirmation()
        await tab.click()  # the owner's click
        return await page.submitted()

    assert asyncio.run(go()) is confirmed


@pytest.mark.usefixtures("_short_wait")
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
