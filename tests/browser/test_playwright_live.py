"""Browser-marked Playwright navigation case (moved verbatim from test_playwright_navigation.py)."""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from infrastructure import playwright_driver

pytestmark = pytest.mark.browser


def test_visible_playwright_reports_job_navigation_405(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    job_url = "https://example.test/jobs/42"
    page = SimpleNamespace(
        url="about:blank",
        is_closed=Mock(return_value=False),
        bring_to_front=AsyncMock(),
        goto=AsyncMock(return_value=SimpleNamespace(status=405)),
        wait_for_load_state=AsyncMock(),
        wait_for_timeout=AsyncMock(),
        evaluate=AsyncMock(return_value={"title": "Method Not Allowed", "description": ""}),
    )
    context = SimpleNamespace(pages=[page], on=Mock())
    launch = AsyncMock(return_value=context)
    playwright = SimpleNamespace(chromium=SimpleNamespace(launch_persistent_context=launch))
    launcher = SimpleNamespace(start=AsyncMock(return_value=playwright))
    monkeypatch.setattr(playwright_driver, "async_playwright", lambda: launcher)
    driver = playwright_driver.PlaywrightFormDriver(tmp_path, headless=True)

    with pytest.raises(RuntimeError, match="HTTP 405 Method Not Allowed"):
        asyncio.run(driver.read_job_posting(job_url))

    launch.assert_awaited_once_with(str(tmp_path), headless=False)
    page.bring_to_front.assert_awaited_once()
    page.goto.assert_awaited_once_with(job_url, wait_until="domcontentloaded")
    page.evaluate.assert_not_awaited()
