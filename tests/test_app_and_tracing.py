"""Tests for the single-file terminal app, 1-step intake readiness, JSONL tracing, and benchmark docs."""

from __future__ import annotations

import asyncio
import stat
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from job_automation import app, bench, bootstrap
from job_automation.config import AppSettings
from job_automation.infrastructure.trace_sink import (
    TracingLLMPort,
    build_trace_publisher,
    build_trace_sink,
    read_recent_traces,
)
from job_automation.shared.ids import RequestId
from job_automation.shared.llm import LLMMessage, LLMPriority, LLMRequest, LLMResult, UsageSnapshot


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

    loaded = app.load_resume(settings, resume, llm_port=_FakeExtractPort())
    assert loaded.personal_info.first_name == "Alex"

    # Immediately ready for `run` without profile/gaps/status/confirm --expected-revision.
    ports = bootstrap.build_pipeline_ports(settings, title="Python Developer", location="CA")
    assert ports.ready() is None

    # Re-loading another résumé works without passing --expected-revision.
    resume2 = tmp_path / "cv2.txt"
    resume2.write_text("# Alex Rivera\nalex@example.test\n\nSkills: Python, SQL\n", encoding="utf-8")
    reloaded = app.load_resume(settings, resume2, llm_port=_FakeExtractPort())
    assert reloaded.revision > loaded.revision

    # Real JSONL traces were written under <app_data_root>/traces/ with 0o600 permissions.
    trace_files = list((settings.app_data_root / "traces").glob("*.jsonl"))
    assert len(trace_files) == 1
    assert stat.S_IMODE(trace_files[0].stat().st_mode) == 0o600
    recent = read_recent_traces(settings.app_data_root, limit=10)
    assert recent and any(row.get("prompt_id") == "candidate.extract" for row in recent)


def test_tracing_llm_port_records_completed_and_failed_calls(tmp_path: Path) -> None:
    root = tmp_path / "data"
    sink = build_trace_sink(root)

    class _DummySchema(BaseModel):
        ok: bool = True

    class _OkPort:
        async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
            return LLMResult(
                request_id=request.request_id,
                parsed=_DummySchema(),
                model_name="writer-model",
                usage=UsageSnapshot(calls=1, prompt_tokens=50, completion_tokens=20),
            )

    class _FailPort:
        async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
            raise RuntimeError("boom")

    req = LLMRequest(
        request_id=RequestId("req-1"),
        schema_name="_DummySchema",
        model_role="MODEL_WRITER",
        priority=LLMPriority.TAILORING,
        max_tokens=100,
        timeout_s=10.0,
        messages=(LLMMessage(role="user", content="hi"),),
    )
    ok_port = TracingLLMPort(_OkPort(), sink, workflow="tailoring", role="MODEL_WRITER", model="writer-model")
    asyncio.run(ok_port.invoke(req, _DummySchema))

    fail_port = TracingLLMPort(_FailPort(), sink, workflow="forms", role="MODEL_FORM", model="form-model")
    with pytest.raises(RuntimeError, match="boom"):
        asyncio.run(fail_port.invoke(req, _DummySchema))

    rows = read_recent_traces(root, limit=5)
    assert len(rows) == 2
    assert rows[0]["event"] == "call.failed" and rows[0]["error"] == "RuntimeError"
    assert rows[1]["event"] == "call.completed" and rows[1]["prompt_tokens"] == 50

    publisher = build_trace_publisher(root)
    with publisher.scope("job_search", "extract_job_requirements"):
        pass
    assert len(read_recent_traces(root, limit=10)) >= 4


def test_archive_database_and_terminal_app_smoke(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = AppSettings(app_data_root=tmp_path / "data")
    resume = tmp_path / "cv.txt"
    resume.write_text("# Alex Rivera\nalex@example.test\n\nSkills: Python\n", encoding="utf-8")
    app.load_resume(settings, resume, llm_port=_FakeExtractPort())
    assert (settings.app_data_root / "application.db").is_file()

    # Interactive terminal app: view traces (5), then quit (q).
    answers = iter(["5", "q"])
    assert app.run_terminal_app(settings, reader=lambda _prompt: next(answers)) == 0
    out = capsys.readouterr().out
    assert "Job Automation" in out and "resume-extraction" in out

    # Archive & reset DB cleanly.
    backup = app.archive_database(settings)
    assert backup is not None and backup.is_file()
    assert not (settings.app_data_root / "application.db").exists()

    # Direct CLI `reset --yes` when already clean.
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(settings.app_data_root))
    assert app.dispatch_cli(["reset", "--yes"]) == 0
    assert "already clean" in capsys.readouterr().out


def test_update_benchmark_docs_deduplicates_prompt_revisions(tmp_path: Path) -> None:
    doc = tmp_path / "README.md"
    rows: list[tuple[str, str, float, float, str, float, bool]] = [
        ("02-match", "job-model-v1", 0.96, 1.0, "0.75", 12.3, True),
    ]
    bench.update_benchmark_docs(rows, live=False, doc_path=doc)
    first = doc.read_text(encoding="utf-8")
    assert "`02-match`" in first and "`job-model-v1`" in first

    # Re-running with the same prompt version does not duplicate history rows.
    bench.update_benchmark_docs(rows, live=False, doc_path=doc)
    second = doc.read_text(encoding="utf-8")
    assert second.count("`job-model-v1`") == 2  # once in Latest Snapshot, once in History

    # Bumping prompt version appends a new history row while keeping the old one.
    rows_v2: list[tuple[str, str, float, float, str, float, bool]] = [
        ("02-match", "job-model-v2", 0.98, 1.0, "0.80", 11.0, True),
    ]
    bench.update_benchmark_docs(rows_v2, live=False, doc_path=doc)
    third = doc.read_text(encoding="utf-8")
    assert "`job-model-v2`" in third and "`job-model-v1`" in third
    assert isinstance(app.format_profile_summary(None), str) and len(app.format_profile_summary(None)) > 0
    _: Any = third
