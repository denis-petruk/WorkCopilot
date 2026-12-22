"""Terminal app: single-step load and archive smoke."""

from __future__ import annotations

import stat
from pathlib import Path

import pytest
from pydantic import BaseModel

from job_automation.entrypoints import app, bootstrap
from job_automation.entrypoints.config import AppSettings
from job_automation.infrastructure.tracing.trace_sink import (
    read_recent_traces,
)
from job_automation.shared.llm import LLMRequest, LLMResult, UsageSnapshot


class _FakeExtractPort:
    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        base = dict.fromkeys(schema.model_fields, None)
        base.update(
            {
                "first_name": "Alex",
                "last_name": "Rivera",
                "skills": [{"name": "Python", "source_category": "Languages"}],
                "experience": [],
                "projects": [],
                "education": [],
                "credentials": [],
                "languages": [],
                "links": [],
                "interests": [],
                "complete": True,
            }
        )
        parsed = schema.model_validate(base)
        return LLMResult(
            request_id=request.request_id,
            parsed=parsed,
            model_name="qwen3.5:9b",
            usage=UsageSnapshot(calls=1, prompt_tokens=120, completion_tokens=45),
        )


def test_single_step_load_resume_is_immediately_ready_and_traced(tmp_path: Path) -> None:
    settings = AppSettings(app_data_root=tmp_path / "data")
    resume = tmp_path / "cv.txt"
    resume.write_text("# Alex Rivera\nalex@example.test\n\nSkills: Python\n", encoding="utf-8")

    loaded = app.load_resume(settings, resume, llm_port=_FakeExtractPort(), private_lines=())
    assert loaded.personal_info.first_name == "Alex"

    # Immediately ready for `run` without profile/gaps/status/confirm --expected-revision.
    ports = bootstrap.build_pipeline_ports(settings, title="Python Developer", location="CA")
    assert ports.ready() is None

    # Re-loading another résumé works without passing --expected-revision.
    resume2 = tmp_path / "cv2.txt"
    resume2.write_text("# Alex Rivera\nalex@example.test\n\nSkills: Python, SQL\n", encoding="utf-8")
    reloaded = app.load_resume(settings, resume2, llm_port=_FakeExtractPort(), private_lines=())
    assert reloaded.revision > loaded.revision

    # Real JSONL traces were written under <app_data_root>/traces/ with 0o600 permissions.
    trace_files = list((settings.app_data_root / "traces").glob("*.jsonl"))
    assert len(trace_files) == 1
    assert stat.S_IMODE(trace_files[0].stat().st_mode) == 0o600
    recent = read_recent_traces(settings.app_data_root, limit=10)
    assert recent and any(row.get("prompt_id") == "candidate.extract" for row in recent)


def test_archive_database_and_terminal_app_smoke(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = AppSettings(app_data_root=tmp_path / "data")
    resume = tmp_path / "cv.txt"
    resume.write_text("# Alex Rivera\nalex@example.test\n\nSkills: Python\n", encoding="utf-8")
    app.load_resume(settings, resume, llm_port=_FakeExtractPort(), private_lines=())
    assert (settings.app_data_root / "application.db").is_file()

    # Interactive terminal app: view traces (4), then quit (q).
    answers = iter(["4", "q"])
    assert app.run_terminal_app(settings, reader=lambda _prompt: next(answers)) == 0
    out = capsys.readouterr().out
    assert "Job Automation" in out and "resume-extraction" in out

    # Archive & reset DB cleanly.
    backup = app.archive_database(settings)
    assert backup is not None and backup.is_file()
    assert not (settings.app_data_root / "application.db").exists()

    # Direct CLI `reset --yes` when already clean.
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(settings.app_data_root))
    assert app.main(["reset", "--yes"]) == 0
    assert "already clean" in capsys.readouterr().out
