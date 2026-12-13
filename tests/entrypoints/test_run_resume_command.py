"""`run --resume` continues an unfinished run through resume_pipeline (S31-04); fakes and tmp_path only."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from job_automation.entrypoints import _job_search, app
from job_automation.entrypoints.config import AppSettings
from job_automation.jobs.application.pipeline import RunReport


def _report(run_id: str, stopped: str, error: str | None = None) -> RunReport:
    fields: dict[str, object] = {
        "run_id": run_id, "last_step": "search", "stopped": stopped, "next_step": error or "Next.",
    }
    if error is not None:
        fields["error"] = error
    return RunReport.model_validate(fields)


def _no_fresh_run(*args: object, **kwargs: object) -> None:
    raise AssertionError("run_pipeline used on a resume")


def test_run_resume_flag_calls_resume_pipeline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:  # S31-04
    seen: dict[str, Any] = {}

    def build(settings: AppSettings, *, title: str, location: str, run_id: str | None = None) -> str:
        seen["build"] = (title, location)
        return "ports"

    async def resume(ports: str, *, run_id: str | None, **limits: float) -> RunReport:
        seen["resume"] = (ports, run_id)
        return _report("run-9", "after_tailoring")

    monkeypatch.setattr(_job_search, "build_pipeline_ports", build)
    monkeypatch.setattr(_job_search, "resume_pipeline", resume)
    monkeypatch.setattr(_job_search, "run_pipeline", _no_fresh_run)
    assert app.main(["run", "--no-form", "--resume", "run-9"]) == 0
    assert seen["resume"] == ("ports", "run-9")
    printed = json.loads(capsys.readouterr().out)
    assert printed["stopped"] == "after_tailoring" and printed["report"].endswith("run-9/report.json")


def test_run_resume_without_unfinished_exits_zero(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:  # S31-04
    seen: dict[str, Any] = {}

    def build(settings: AppSettings, *, title: str, location: str, run_id: str | None = None) -> str:
        return "ports"

    async def resume(ports: str, *, run_id: str | None, **limits: float) -> RunReport:
        seen["run_id"] = run_id
        return _report("run-0", "no_postings", "run:no_unfinished")

    monkeypatch.setattr(_job_search, "build_pipeline_ports", build)
    monkeypatch.setattr(_job_search, "resume_pipeline", resume)
    monkeypatch.setattr(_job_search, "run_pipeline", _no_fresh_run)
    assert app.main(["run", "--no-form", "--resume"]) == 0
    assert seen["run_id"] is None
    printed = json.loads(capsys.readouterr().out)
    assert printed["stopped"] == "no_postings" and "run:no_unfinished" in printed["next_step"]


def _recording(seen: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    def build(settings: AppSettings, *, title: str, location: str, run_id: str | None = None) -> str:
        seen["build_run_id"] = run_id
        return "ports"

    async def resume(ports: str, *, run_id: str | None, **limits: float) -> RunReport:
        seen["resume_run_id"] = run_id
        return _report(run_id or "run-0", "after_tailoring")

    monkeypatch.setattr(_job_search, "build_pipeline_ports", build)
    monkeypatch.setattr(_job_search, "resume_pipeline", resume)
    monkeypatch.setattr(_job_search, "run_pipeline", _no_fresh_run)


def test_resume_ports_are_built_for_the_given_run(monkeypatch: pytest.MonkeyPatch) -> None:  # P4-F2
    seen: dict[str, Any] = {}
    _recording(seen, monkeypatch)
    assert app.main(["run", "--no-form", "--resume", "run-9"]) == 0
    assert (seen["build_run_id"], seen["resume_run_id"]) == ("run-9", "run-9")


def test_resume_ports_are_built_for_the_latest_unfinished_run(monkeypatch: pytest.MonkeyPatch) -> None:  # P4-F2
    seen: dict[str, Any] = {}
    _recording(seen, monkeypatch)
    monkeypatch.setattr(_job_search, "_unfinished_run", lambda settings: "run-7")
    assert app.main(["run", "--no-form", "--resume"]) == 0
    assert (seen["build_run_id"], seen["resume_run_id"]) == ("run-7", "run-7")


def test_fresh_run_builds_ports_without_run_id(monkeypatch: pytest.MonkeyPatch) -> None:  # P4-F2
    seen: dict[str, Any] = {}
    _recording(seen, monkeypatch)

    async def run(ports: str, **limits: float) -> RunReport:
        return _report("run-1", "after_tailoring")

    monkeypatch.setattr(_job_search, "run_pipeline", run)
    assert app.main(["run", "--no-form"]) == 0
    assert seen["build_run_id"] is None


def test_resume_ports_read_the_earlier_runs_files(tmp_path: Path) -> None:  # P4-F2
    from job_automation.entrypoints import bootstrap

    settings = AppSettings(app_data_root=tmp_path / "application")
    first = bootstrap.build_pipeline_ports(settings, title="Dev", location="CA")
    first.write("", "batch-1.json", [{"n": 1}])
    first.close()
    wrong = bootstrap.build_pipeline_ports(settings, title="Dev", location="CA")
    assert wrong.read is not None and wrong.read("", "batch-1.json") is None
    wrong.close()
    again = bootstrap.build_pipeline_ports(settings, title="Dev", location="CA", run_id=first.run_id)
    try:
        assert again.read is not None and again.read("", "batch-1.json") is not None
    finally:
        again.close()
