"""ChromePage over fake tabs: value-free errors, what counts as submitted, cookie banners and next labels."""

from __future__ import annotations

import asyncio
import logging
import re
import traceback
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any, cast

import pytest
from patchright.async_api import Error, Page, TimeoutError

from job_automation.forms.ports import PageError
from job_automation.infrastructure.browser import chrome_page
from job_automation.infrastructure.browser.chrome_page import _NEXT, ChromePage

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

    def get_by_role(self, *_: Any, **__: Any) -> _Loc:
        return _Loc(self, None)

    async def wait_for_load_state(self, *_: Any, **__: Any) -> None:
        return None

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


def test_login_password_error_hides_secret(caplog: pytest.LogCaptureFixture) -> None:
    """FIX-R2-01"""
    fake = _Page()
    page = ChromePage(fake)  # type: ignore[arg-type]
    fake.fail = TimeoutError(f"fill({_SECRET}) timed out")
    with pytest.raises(PageError) as info:
        asyncio.run(page.auth("login", "", _SECRET))
    assert (info.value.code, info.value.step) == ("browser_timeout", "login")
    _assert_clean(info.value, caplog)


def test_fill_ok_unchanged(caplog: pytest.LogCaptureFixture) -> None:
    """FIX-R2-01"""
    caplog.set_level(logging.DEBUG)
    fake = _Page()
    asyncio.run(ChromePage(fake).fill("f1", "hello"))  # type: ignore[arg-type]
    assert fake.filled == ["hello"]


class _Boom(_Page):
    """A page whose named call raises a vendor error (a closed page) while the rest succeeds."""

    def __init__(self, name: str) -> None:
        super().__init__()
        self.name = name

    async def wait_for_load_state(self, *_: Any, **__: Any) -> None:
        if self.name == "settle":
            raise Error("Target page, context or browser has been closed")

    async def inner_text(self, _: str) -> str:
        if self.name == "inner_text":
            raise Error("Target closed")
        return ""

    async def goto(self, *_: Any, **__: Any) -> None:
        raise Error("goto https://x.test failed")

    def get_by_text(self, *_: Any, **__: Any) -> _Loc:
        return _BoomLoc(self)

    def locator(self, _: str) -> _Loc:
        return _BoomLoc(self)


class _BoomLoc(_Loc):
    def __init__(self, page: _Boom) -> None:
        super().__init__(page, None)
        self.boom = page.name

    async def wait_for(self, **_: Any) -> None:
        raise Error("Target closed")

    async def count(self) -> int:
        raise Error("Target closed")

    async def all(self) -> list[_Loc]:
        if self.boom == "count":
            raise Error("Target closed")
        return [self]


@pytest.mark.parametrize("name", ["settle", "inner_text", "count"])
@pytest.mark.parametrize(
    ("call", "step"),
    [(lambda page: page.auth("login", "", ""), "login"), (lambda page: page.enter_code("123"), "code_entry")],
    ids=["auth", "enter_code"],
)
def test_every_auth_call_is_mapped(
    call: Callable[[ChromePage], Coroutine[Any, Any, Any]], step: str, name: str
) -> None:
    """CR1-3: _settle, inner_text and count raise PageError, not a raw vendor Error."""
    with pytest.raises(PageError) as info:
        asyncio.run(call(ChromePage(_Boom(name))))  # type: ignore[arg-type]
    assert info.value.step == step and info.value.__context__ is None


def test_submitted_closed_page_is_page_error() -> None:
    with pytest.raises(PageError) as info:
        asyncio.run(ChromePage(_Boom("inner_text")).submitted())  # type: ignore[arg-type]
    assert info.value.__context__ is None


def test_snapshot_retry_wait_maps_closed_page() -> None:
    class _P(_Boom):
        async def evaluate(self, _: str) -> dict[str, Any]:
            raise Error("Execution context was destroyed")

    with pytest.raises(PageError) as info:
        asyncio.run(ChromePage(_P("settle")).snapshot())  # type: ignore[arg-type]
    assert info.value.step == "snapshot" and info.value.__context__ is None


def test_launch_goto_error_is_page_error(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Ctx:
        pages = [_Boom("x")]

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
        asyncio.run(ChromePage.launch("https://x.test", Path("/tmp/p")))  # noqa: S108
    assert info.value.step == "navigate" and "x.test" not in str(info.value)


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
        page = chrome_page.ChromePage(_Tab(url, text))  # type: ignore[arg-type]
        await page.submit()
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


class _Button:
    def __init__(self, page: Any) -> None:
        self.page = page

    async def is_visible(self) -> bool:
        return True

    async def click(self, *, timeout: int) -> None:
        self.page.events.append("click")
        if not self.page.survives:
            self.page.banner = False


class _Listing:
    def __init__(self, items: list[Any]) -> None:
        self.items = items

    async def all(self) -> list[Any]:
        return self.items


class _Banner:
    def __init__(self, page: Any) -> None:
        self.page = page

    async def is_visible(self) -> bool:
        return bool(self.page.banner)

    def get_by_role(self, role: str, *, name: re.Pattern[str]) -> _Listing:
        return _Listing([_Button(self.page)] if name.fullmatch(self.page.label) else [])


class _CookiePage:
    def __init__(self, label: str = "", survives: bool = False) -> None:
        self.label, self.banner, self.survives = label, bool(label), survives
        self.events: list[str] = []

    def locator(self, selector: str) -> _Listing:
        return _Listing([_Banner(self)] if self.banner else [])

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
    page = _CookiePage(label, survives)
    snap = asyncio.run(ChromePage(cast(Page, page)).snapshot())
    assert page.events == events and snap.cookie_banner_survived is survives


def test_navigation_never_uses_submit_or_loose_text_matches() -> None:
    assert all(_NEXT.fullmatch(label) for label in ("Save & Continue", "Next", "Continue", "Next step"))
    assert not any(
        _NEXT.fullmatch(label) for label in ("Save", "Continue and submit", "Continue anyway", "See next jobs")
    )
