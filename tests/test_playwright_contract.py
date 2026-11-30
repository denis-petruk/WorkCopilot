"""Phase 16: browser factory contract; the lane refuses Playwright and never goes headless."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from support.fake_ats import FakeAtsBrowser

from application.ports import BrowserFormDriver
from infrastructure import browser_factory
from infrastructure.playwright_driver import PlaywrightFormDriver


def test_lane_refuses_playwright() -> None:
    with pytest.raises(ValueError):
        browser_factory.build_browser(test_lane=True, fake=PlaywrightFormDriver())


def test_lane_without_fake_is_refused() -> None:
    with pytest.raises(ValueError):
        browser_factory.build_browser(test_lane=True)


def test_lane_returns_injected_fake() -> None:
    fake = FakeAtsBrowser("standard_form")
    browser: BrowserFormDriver = browser_factory.build_browser(test_lane=True, fake=fake)
    assert browser is fake


def test_default_builds_headed_playwright_without_launching(monkeypatch: pytest.MonkeyPatch) -> None:
    from infrastructure.mcp_browser_server import McpBrowserFormDriver

    captured: dict[str, Any] = {}
    mcp_captured: dict[str, Any] = {}

    class _Stub:
        def __init__(self, user_data_dir: Path | str = ".browser_profile", *, headless: bool = False,
                     upload_roots: tuple[Path, ...] = ()) -> None:
            captured["user_data_dir"] = user_data_dir
            captured["headless"] = headless
            captured["upload_roots"] = upload_roots

    orig_init = McpBrowserFormDriver.__init__

    def _spy_init(self: Any, driver: Any = None, *, server: Any = None, upload_roots: tuple[Path, ...] = ()) -> None:
        mcp_captured["upload_roots"] = upload_roots
        orig_init(self, driver, server=server, upload_roots=upload_roots)

    monkeypatch.setattr(browser_factory, "PlaywrightFormDriver", _Stub)
    monkeypatch.setattr(McpBrowserFormDriver, "__init__", _spy_init)
    roots = (Path("/tmp/output"),)
    browser = browser_factory.build_browser(test_lane=False, user_data_dir=Path(".profile"), upload_roots=roots)
    assert isinstance(browser, McpBrowserFormDriver)
    assert isinstance(browser._driver, _Stub)
    assert captured == {"user_data_dir": Path(".profile"), "headless": False, "upload_roots": roots}
    assert mcp_captured == {"upload_roots": roots}


def test_headless_true_is_ignored_for_ats(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[bool] = []

    class _Stub:
        def __init__(self, user_data_dir: Path | str = ".browser_profile", *, headless: bool = False,
                     upload_roots: tuple[Path, ...] = ()) -> None:
            seen.append(headless)

    monkeypatch.setattr(browser_factory, "PlaywrightFormDriver", _Stub)
    browser_factory.build_browser(test_lane=False, headless=True)
    assert seen == [False]


def test_factory_exposes_no_submit_capability() -> None:
    assert not hasattr(browser_factory, "submit_application")


def test_playwright_refuses_test_lane(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JOB_AGENT_TEST_LANE", "1")
    with pytest.raises(ValueError, match="test lane"):
        PlaywrightFormDriver()
