"""The four commands: a load is ready and traced, archive and reset work, and nothing can submit (synthetic)."""

from __future__ import annotations

import argparse
import stat
from pathlib import Path

import pytest

from job_automation.entrypoints import app, bootstrap
from job_automation.entrypoints.config import AppSettings
from tests.support.offline import ExtractPort
from tests.support.traces import read_recent_traces


def test_load_is_ready_and_traced_then_archive_and_reset_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = AppSettings(app_data_root=tmp_path / "data")
    resume = tmp_path / "cv.txt"
    resume.write_text("# Alex Rivera\nalex@example.test\n\nSkills: Python\n", encoding="utf-8")
    loaded = app.load_resume(settings, resume, llm_port=ExtractPort(), private_lines=())
    assert loaded.personal_info.first_name == "Alex"
    # Immediately ready for a run, and another load needs no revision number.
    assert bootstrap.build_pipeline_ports(settings, title="Python Developer", location="CA").ready() is None
    resume.write_text("# Alex Rivera\nalex@example.test\n\nSkills: Python, SQL\n", encoding="utf-8")
    assert app.load_resume(settings, resume, llm_port=ExtractPort(), private_lines=()).revision > loaded.revision

    [trace] = (settings.app_data_root / "traces").glob("*.jsonl")
    assert stat.S_IMODE(trace.stat().st_mode) == 0o600
    assert any(row.get("prompt_id") == "candidate.extract" for row in read_recent_traces(settings.app_data_root))

    backup = app.archive_database(settings)
    assert backup is not None and backup.is_file() and not (settings.app_data_root / "application.db").exists()
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(settings.app_data_root))
    assert app.main(["reset", "--yes"]) == 0 and "already clean" in capsys.readouterr().out


def test_no_arguments_opens_the_page(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []

    def web(args: argparse.Namespace) -> int:
        opened.append(args.action)
        return 0

    monkeypatch.setitem(app._COMMANDS, "web", web)
    assert app.main([]) == 0 and opened == ["web"]


@pytest.mark.parametrize("answer", [EOFError, KeyboardInterrupt])
def test_leaving_the_privacy_preview_sends_nothing(
    answer: type[BaseException], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Ctrl-D or Ctrl-C at the preview is not the Enter that means "send"."""
    sent: list[object] = []

    async def invoke(self: object, request: object, schema: object) -> None:
        sent.append(request)

    def leave(prompt: str = "") -> str:
        raise answer

    monkeypatch.setattr("job_automation.infrastructure.llm.http_chat.NvidiaLLMAdapter.invoke", invoke)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", leave)
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("NVIDIA_API_KEY", "synthetic")
    resume = tmp_path / "cv.txt"
    resume.write_text("# Alex Rivera\nalex@example.test\n\nSkills: Python\n", encoding="utf-8")
    assert app.main(["load", str(resume)]) != 0
    assert sent == []


@pytest.mark.parametrize("argv", [["auto", "--submit"], ["web", "--submit"], ["final-review", "--set", "off"], ["run"]])
def test_cli_cannot_enable_automatic_submission(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as refused:
        app.main(argv)
    assert refused.value.code == 2


@pytest.mark.parametrize("argv", [["load", "cv.txt"], ["web"], [], ["auto"], ["reset"]])
def test_a_provider_left_in_env_from_an_earlier_version_gives_one_line(
    argv: list[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("JOB_AGENT_LLM_PROVIDER", "ollama")
    monkeypatch.setenv("JOB_AGENT_MAIL_HOST", "mail.example.test")  # a removed setting is ignored
    assert app.main(argv) == 2
    [line] = capsys.readouterr().err.splitlines()
    assert line.startswith("config:nvidia_only:") and not (tmp_path / "data").exists()
