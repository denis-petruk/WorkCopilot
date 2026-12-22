"""Terminal app: single-step load and archive smoke."""

from __future__ import annotations

import stat
from pathlib import Path

import pytest

from job_automation.entrypoints import app, bootstrap
from job_automation.entrypoints.config import AppSettings
from job_automation.infrastructure.tracing.trace_sink import read_recent_traces
from tests.support.offline import ExtractPort


def test_load_is_ready_and_traced_then_the_menu_archive_and_reset_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = AppSettings(app_data_root=tmp_path / "data")
    resume = tmp_path / "cv.txt"
    resume.write_text("# Alex Rivera\nalex@example.test\n\nSkills: Python\n", encoding="utf-8")
    loaded = app.load_resume(settings, resume, llm_port=ExtractPort(), private_lines=())
    assert loaded.personal_info.first_name == "Alex"
    # Immediately ready for `run`, and another load needs no --expected-revision.
    assert bootstrap.build_pipeline_ports(settings, title="Python Developer", location="CA").ready() is None
    resume.write_text("# Alex Rivera\nalex@example.test\n\nSkills: Python, SQL\n", encoding="utf-8")
    assert app.load_resume(settings, resume, llm_port=ExtractPort(), private_lines=()).revision > loaded.revision

    [trace] = (settings.app_data_root / "traces").glob("*.jsonl")
    assert stat.S_IMODE(trace.stat().st_mode) == 0o600
    assert any(row.get("prompt_id") == "candidate.extract" for row in read_recent_traces(settings.app_data_root))

    answers = iter(["4", "q"])  # the menu: view traces, then quit
    assert app.run_terminal_app(settings, reader=lambda _: next(answers)) == 0
    out = capsys.readouterr().out
    assert "Job Automation" in out and "resume-extraction" in out

    backup = app.archive_database(settings)
    assert backup is not None and backup.is_file() and not (settings.app_data_root / "application.db").exists()
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(settings.app_data_root))
    assert app.main(["reset", "--yes"]) == 0 and "already clean" in capsys.readouterr().out
