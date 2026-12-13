"""Employer text HTTP client ownership."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest

from job_automation.infrastructure.search import employer_text


def test_owned_http_client_is_closed_and_injected_one_is_not(monkeypatch: pytest.MonkeyPatch) -> None:
    """S09-11"""
    closed: list[bool] = []

    def ok(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<p>Python required</p>")

    class _Client(httpx.AsyncClient):
        def __init__(self, **_: Any) -> None:
            super().__init__(transport=httpx.MockTransport(ok))

        async def aclose(self) -> None:
            closed.append(True)
            await super().aclose()

    injected = httpx.AsyncClient(transport=httpx.MockTransport(ok))
    assert asyncio.run(employer_text.HttpEmployerText(max_bytes=1000, client=injected).fetch_text("https://a.test"))
    assert not injected.is_closed
    monkeypatch.setattr(httpx, "AsyncClient", _Client)
    owned = employer_text.HttpEmployerText(max_bytes=1000)
    assert asyncio.run(owned.fetch_text("https://a.test")) == "Python required" and closed == [True]
