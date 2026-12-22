"""FIX-R2-01: ChromePage turns every vendor error into a PageError that carries no value and no chain."""

from __future__ import annotations

import asyncio
import logging
import traceback
from pathlib import Path
from typing import Any

import pytest
from patchright.async_api import Error, TimeoutError

from job_automation.forms.ports import PageError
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
def test_auth_maps_every_call(name: str) -> None:
    """CR1-3: _settle, inner_text and count raise PageError, not a raw vendor Error."""
    with pytest.raises(PageError) as info:
        asyncio.run(ChromePage(_Boom(name)).auth("login", "", ""))  # type: ignore[arg-type]
    assert info.value.step == "login" and info.value.__context__ is None


@pytest.mark.parametrize("name", ["settle", "inner_text", "count"])
def test_enter_code_maps_every_call(name: str) -> None:
    with pytest.raises(PageError) as info:
        asyncio.run(ChromePage(_Boom(name)).enter_code("123"))  # type: ignore[arg-type]
    assert info.value.step == "code_entry" and info.value.__context__ is None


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
    from job_automation.infrastructure.browser import chrome_page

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
