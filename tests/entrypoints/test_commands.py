"""The command line: the page by default, and nothing that could submit (synthetic)."""

from __future__ import annotations

from pathlib import Path

import pytest

from job_automation.entrypoints import app, web


def test_no_arguments_opens_the_page(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[tuple[int, bool]] = []

    def serve(port: int, *, open_browser: bool) -> int:
        opened.append((port, open_browser))
        return 0

    monkeypatch.setattr(web, "serve", serve)
    assert app.main([]) == 0 and app.main(["web", "--port", "8123", "--no-browser"]) == 0
    assert opened == [(0, True), (8123, False)]


@pytest.mark.parametrize("argv", [
    ["auto"], ["load", "cv.txt"], ["run"], ["reset"], ["web", "--submit"], ["final-review", "--set", "off"],
])  # fmt: skip
def test_there_is_no_other_command_and_no_submit_option(
    argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as refused:
        app.main(argv)
    assert refused.value.code == 2 and "cv.txt" not in capsys.readouterr().err


def test_a_setting_that_does_not_work_gives_one_line(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("JOB_AGENT_DAILY_APPLICATION_CAP", "0")
    assert app.main([]) == 2
    [line] = capsys.readouterr().err.splitlines()
    assert "daily_application_cap" in line.casefold() and not (tmp_path / "data").exists()
