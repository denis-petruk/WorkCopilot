"""Browser waits, JD read narrowing and launch leaks."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from job_automation.infrastructure.browser import chrome_page
from job_automation.infrastructure.browser.chrome_page import ChromePage, _settle
from job_automation.infrastructure.browser.jd_page import ChromeJDPage
from tests.support.jd_launcher import _Launcher

JD_URL = "https://jobs.example.test/1"


@pytest.mark.parametrize("error", [ModuleNotFoundError("patchright"), RuntimeError("bug")])
def test_jd_launcher_import_error_propagates(error: Exception) -> None:
    class _Bad(_Launcher):
        async def launch(self, **kwargs: object) -> Any:
            raise error

    with pytest.raises(type(error)):
        asyncio.run(ChromeJDPage(launcher=_Bad()).read(JD_URL))


def test_jd_timeout_reads_status_zero(capsys: pytest.CaptureFixture[str]) -> None:
    from patchright.async_api import TimeoutError as BrowserTimeout

    launcher = _Launcher()

    async def slow(url: str, **kwargs: object) -> None:
        raise BrowserTimeout("Timeout 30000ms exceeded")

    launcher.context.page.goto = slow  # type: ignore[method-assign]
    read = asyncio.run(ChromeJDPage(launcher=launcher, timeout_s=1).read(JD_URL))
    assert (read.status, read.blocks) == (0, ())
    assert launcher.context.closed
    assert "TimeoutError" in capsys.readouterr().err


def test_jd_read_logs_error_class(capsys: pytest.CaptureFixture[str]) -> None:
    asyncio.run(ChromeJDPage(launcher=_Launcher(fail=True)).read(JD_URL))
    assert capsys.readouterr().err.strip() == "jd_page:Error"


def test_settle_never_uses_networkidle() -> None:
    from patchright.async_api import TimeoutError as BrowserTimeout

    waits: list[tuple[str, float | None]] = []

    class _Page:
        async def wait_for_load_state(self, state: str, *, timeout: float | None = None) -> None:
            waits.append((state, timeout))
            if state == "networkidle":
                raise AssertionError("networkidle")
            raise BrowserTimeout("slow dom")

    asyncio.run(_settle(_Page(), "click"))  # type: ignore[arg-type]
    assert waits == [("domcontentloaded", 5_000)]


def test_launch_stops_runtime_when_context_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[str] = []

    class _Runtime:
        async def start(self) -> _Runtime:
            self.chromium = SimpleNamespace(launch_persistent_context=self._launch)
            return self

        async def _launch(self, *_: object, **__: object) -> object:
            raise RuntimeError("profile locked")

        async def stop(self) -> None:
            events.append("runtime")

    monkeypatch.setattr(chrome_page, "start_runtime", _Runtime)
    with pytest.raises(RuntimeError, match="profile locked"):
        asyncio.run(ChromePage.launch(JD_URL, Path("profile")))
    assert events == ["runtime"]
