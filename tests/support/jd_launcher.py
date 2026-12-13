"""Shared test helpers extracted from the former test_jd_page."""

from __future__ import annotations

from typing import Any

from patchright.async_api import Error as BrowserError


class _Page:
    def __init__(self, fail: bool) -> None:
        self.fail, self.url = fail, ""
        self.goto_kwargs: dict[str, object] = {}

    async def goto(self, url: str, **kwargs: object) -> Any:
        self.goto_kwargs = kwargs
        if self.fail:
            raise BrowserError("net::ERR_NAME_NOT_RESOLVED")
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
