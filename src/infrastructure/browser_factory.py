"""Composition point selecting the browser adapter; the test lane can never use Playwright."""

from __future__ import annotations

from pathlib import Path

from application.fake_ats import FakeAtsBrowser
from application.ports import BrowserFormDriver
from infrastructure.mcp_browser_server import McpBrowserFormDriver
from infrastructure.playwright_driver import PlaywrightFormDriver


def build_browser(
    *,
    test_lane: bool,
    fake: BrowserFormDriver | None = None,
    headless: bool = False,
    user_data_dir: Path | None = None,
    upload_roots: tuple[Path, ...] = (),
) -> BrowserFormDriver:
    """Return the synthetic browser in the test lane and MCP-wrapped always-headed Playwright otherwise."""
    if test_lane:
        if type(fake) is not FakeAtsBrowser:
            raise ValueError("The synthetic test lane requires a non-Playwright fake browser")
        return fake
    driver = PlaywrightFormDriver(
        user_data_dir=user_data_dir if user_data_dir is not None else ".browser_profile",
        headless=False,
        upload_roots=upload_roots,
    )
    return McpBrowserFormDriver(driver, upload_roots=upload_roots)
