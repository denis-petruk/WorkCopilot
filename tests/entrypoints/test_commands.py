"""The command line: the page by default, ``reset``, and nothing that could submit (synthetic)."""

from __future__ import annotations

from pathlib import Path

import pytest

from job_automation.entrypoints import app, web
from job_automation.entrypoints.config import AppSettings
from tests.support.web_rig import read_resume, resume_pdf


def test_no_arguments_opens_the_page(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[tuple[int, bool]] = []

    def serve(port: int, *, open_browser: bool) -> int:
        opened.append((port, open_browser))
        return 0

    monkeypatch.setattr(web, "serve", serve)
    assert app.main([]) == 0 and app.main(["web", "--port", "8123", "--no-browser"]) == 0
    assert opened == [(0, True), (8123, False)]


def test_reset_archives_the_profile_after_a_yes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "data"
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(root))
    read_resume(AppSettings(), resume_pdf(), private=[])
    for answer in (EOFError, KeyboardInterrupt):  # leaving the question is not a yes

        def leave(prompt: str = "", error: type[BaseException] = answer) -> str:
            raise error

        monkeypatch.setattr("builtins.input", leave)
        assert app.main(["reset"]) == 0 and (root / "application.db").is_file()
    monkeypatch.setattr("builtins.input", lambda prompt="": "yes")
    assert app.main(["reset"]) == 0
    assert list(root.glob("application.db.bak-*")) and not (root / "application.db").exists()
    assert app.main(["reset", "--yes"]) == 0 and "already clean" in capsys.readouterr().out


@pytest.mark.parametrize("argv", [
    ["auto"], ["load", "cv.txt"], ["run"], ["web", "--submit"], ["final-review", "--set", "off"],
])  # fmt: skip
def test_there_is_no_other_command_and_no_submit_option(
    argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as refused:
        app.main(argv)
    assert refused.value.code == 2 and "cv.txt" not in capsys.readouterr().err


@pytest.mark.parametrize("argv", [["web"], [], ["reset"]])
def test_a_provider_left_in_env_from_an_earlier_version_gives_one_line(
    argv: list[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("JOB_AGENT_LLM_PROVIDER", "ollama")
    monkeypatch.setenv("JOB_AGENT_MAIL_HOST", "mail.example.test")  # a removed setting is ignored
    assert app.main(argv) == 2
    [line] = capsys.readouterr().err.splitlines()
    assert line.startswith("config:nvidia_only:") and not (tmp_path / "data").exists()
