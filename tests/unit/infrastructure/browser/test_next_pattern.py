"""Navigation must not click a bare save button (S41-05c, S41-06c)."""

import asyncio
import re
from typing import Any, cast

import pytest
from patchright.async_api import Error
from patchright.async_api import Page as BrowserPage

from job_automation.forms.ports import PageError
from job_automation.infrastructure.browser.chrome_page import _NEXT, ChromePage


def test_next_does_not_match_bare_save() -> None:
    assert not _NEXT.search("Save")
    assert all(_NEXT.search(label) for label in ("Save & Continue", "Next", "Continue"))


def test_bare_save_never_clicked_on_empty_page() -> None:
    clicked: list[str] = []

    class Locator:
        def __init__(self, matches: bool) -> None:
            self.first = self
            self.matches = matches

        async def click(self) -> None:
            if self.matches:
                clicked.append("Save")
                return
            raise Error("no button")

    class Page:
        def get_by_role(self, role: str, *, name: re.Pattern[str]) -> Any:
            return Locator(bool(name.search("Save")))

    with pytest.raises(PageError):
        asyncio.run(ChromePage(cast(BrowserPage, Page())).advance())
    assert not clicked
