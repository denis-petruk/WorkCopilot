"""ChromePage._locate: a data-ja-id must match exactly one node (fake locators, no Chrome)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from job_automation.forms.ports import PageError
from job_automation.infrastructure.browser.chrome_page import ChromePage

_SECRET = "s3cret-value-123"


class _Node:
    def __init__(self, log: list[str]) -> None:
        self.log = log

    async def evaluate(self, _: str) -> str:
        return "input"

    async def fill(self, value: str) -> None:
        self.log.append(f"fill:{value}")

    async def set_input_files(self, path: str) -> None:
        self.log.append(f"upload:{path}")


class _Loc:
    def __init__(self, matches: int, log: list[str]) -> None:
        self.matches, self.log = matches, log

    async def all(self) -> list[_Node]:
        return [_Node(self.log) for _ in range(self.matches)]


class _FakePage:
    def __init__(self, matches: int) -> None:
        self.matches, self.log = matches, list[str]()

    def locator(self, _: str) -> _Loc:
        return _Loc(self.matches, self.log)

    async def wait_for_load_state(self, _: str, **__: Any) -> None:
        return None


def _page(fake: _FakePage) -> ChromePage:
    return ChromePage(fake)  # type: ignore[arg-type]


def test_fill_on_duplicate_ja_id_raises_field_ambiguous() -> None:
    """S33-01"""
    fake = _FakePage(2)
    with pytest.raises(PageError) as info:
        asyncio.run(_page(fake).fill("f7", _SECRET))
    err = info.value
    assert (err.code, err.step, err.field_id) == ("field_ambiguous", "fill", "f7")
    assert _SECRET not in str(err) and _SECRET not in repr(err.args)
    assert err.__context__ is None and err.__cause__ is None and fake.log == []


def test_fill_on_missing_ja_id_raises_field_missing() -> None:
    """S33-01"""
    with pytest.raises(PageError) as info:
        asyncio.run(_page(_FakePage(0)).fill("f7", _SECRET))
    err = info.value
    assert (err.code, err.step, err.field_id) == ("field_missing", "fill", "f7")
    assert _SECRET not in str(err) and err.__context__ is None and err.__cause__ is None


def test_upload_routes_through_locate() -> None:
    """S33-04"""
    fake = _FakePage(1)
    asyncio.run(_page(fake).upload("f1", "/tmp/cv.pdf"))
    assert fake.log == ["upload:/tmp/cv.pdf"]
    with pytest.raises(PageError) as info:
        asyncio.run(_page(_FakePage(2)).upload("f1", "/tmp/cv.pdf"))
    assert (info.value.code, info.value.step) == ("field_ambiguous", "upload")
