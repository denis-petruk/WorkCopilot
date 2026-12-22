"""The Greenhouse embed form is a valid destination for its own board and posting id only (local fixture)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from job_automation.forms.ports import PageError
from job_automation.infrastructure.browser.chrome_page import ChromePage

_HTML = (Path(__file__).parents[2] / "fixtures" / "forms" / "greenhouse_form.html").read_text(encoding="utf-8")
_EMBED = "https://job-boards.greenhouse.io/embed/job_app?for=example&token=42"


def _open(expected: str, landed: str) -> None:
    """Snapshot the fixture served at ``landed`` by a page that expects ``expected``; nothing leaves the machine."""
    from patchright.async_api import Error  # noqa: PLC0415
    from patchright.async_api import async_playwright as start_runtime  # noqa: PLC0415

    async def go() -> None:
        async with start_runtime() as runtime:
            try:
                browser = await runtime.chromium.launch(channel="chrome")
            except Error:
                pytest.skip("Chrome is not installed")
            try:
                tab = await browser.new_page()
                await tab.route("**/*", lambda route: route.fulfill(status=200, content_type="text/html", body=_HTML))
                page = ChromePage(tab, expected_greenhouse_url=expected)
                await tab.goto(landed)
                assert (await page.snapshot()).fields
            finally:
                await browser.close()

    asyncio.run(go())


@pytest.mark.parametrize("landed", [_EMBED, _EMBED + "&gh_src=abc"])
def test_embed_form_of_the_same_posting_is_accepted(landed: str) -> None:
    _open(_EMBED, landed)


@pytest.mark.parametrize(
    "landed",
    [
        "https://job-boards.greenhouse.io/embed/job_app?for=example&token=43",
        "https://job-boards.greenhouse.io/embed/job_app?for=other&token=42",
        "https://job-boards.greenhouse.io/embed/job_app?for=example",
        "https://job-boards.greenhouse.io/embed/job_board?for=example&token=42",
        "https://example.test/embed/job_app?for=example&token=42",
    ],
)
def test_another_posting_board_or_host_is_refused(landed: str) -> None:
    with pytest.raises(PageError, match="unexpected_destination"):
        _open(_EMBED, landed)
