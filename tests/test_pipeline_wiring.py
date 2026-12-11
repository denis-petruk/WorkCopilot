"""`run` goes through the bounded pipeline; building its ports makes no network call (S11-09)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from job_automation import bootstrap, job_search_cli
from job_automation.config import AppSettings
from job_automation.jobs.pipeline import PipelinePorts, RunReport


def _report(stopped: str) -> RunReport:
    return RunReport.model_validate(
        {"run_id": "run-1", "last_step": "search", "stopped": stopped, "next_step": "Next."}
    )


@pytest.mark.parametrize(("stopped", "code"), [("after_tailoring", 0), ("error", 1)])
def test_run_calls_the_pipeline_not_the_old_driver(
    stopped: str, code: int, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:  # S11-09
    seen: dict[str, Any] = {}

    def build(settings: AppSettings, *, title: str, location: str) -> str:
        seen["build"] = (title, location)
        return "ports"

    async def run(ports: str, **limits: float) -> RunReport:
        seen["run"] = ports
        return _report(stopped)

    async def old(*args: object, **kwargs: object) -> dict[str, object]:
        raise AssertionError("old driver used")

    monkeypatch.setattr(job_search_cli, "build_pipeline_ports", build)
    monkeypatch.setattr(job_search_cli, "run_pipeline", run)
    monkeypatch.setattr(job_search_cli, "_run", old)
    assert job_search_cli.main(["run", "--no-form", "--title", "Python Developer", "--location", "CA"]) == code
    assert (seen["build"], seen["run"]) == (("Python Developer", "CA"), "ports")
    printed = json.loads(capsys.readouterr().out)
    assert printed["stopped"] == stopped and printed["report"].endswith("run-1/report.json")


def test_build_pipeline_ports_is_offline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # S11-09
    import socket

    def no_network(*args: object, **kwargs: object) -> None:
        raise AssertionError("network used")

    monkeypatch.setattr(socket, "create_connection", no_network)
    settings = AppSettings(app_data_root=tmp_path / "application")
    ports = bootstrap.build_pipeline_ports(settings, title="Python Developer", location="Toronto, Ontario, CA")
    assert isinstance(ports, PipelinePorts)
    assert (ports.query.work_mode, ports.query.city, ports.query.providers) == ("onsite", "Toronto", ("indeed",))
    assert ports.seen(["unknown"]) == {}
    ports.write("abc", "match.json", {"route": "skip"})
    ports.write("abc", "resume.txt", "Synthetic")
    folder = settings.app_data_root / "output" / ports.run_id / "abc"
    assert json.loads((folder / "match.json").read_text()) == {"route": "skip"}
    assert (folder / "resume.txt").read_text() == "Synthetic"


@pytest.mark.parametrize(("title", "location"), [("", ""), ("Python Developer", "Toronto, CA")])
def test_build_pipeline_ports_needs_title_and_location(tmp_path: Path, title: str, location: str) -> None:  # S11-09
    with pytest.raises(ValueError, match="run:title_and_location_required"):
        bootstrap.build_pipeline_ports(AppSettings(app_data_root=tmp_path), title=title, location=location)


def test_ready_reports_missing_candidate_and_catalog(tmp_path: Path) -> None:  # FRF-02
    ports = bootstrap.build_pipeline_ports(AppSettings(app_data_root=tmp_path), title="Dev", location="CA")
    assert ports.ready() == "run:no_candidate"
    candidate = SimpleNamespace(intake_status="ready")
    empty = SimpleNamespace(skills=())
    ready = bootstrap._ready(
        cast(Any, SimpleNamespace(get_active_candidate=lambda: (candidate, None))),
        cast(Any, SimpleNamespace(load_catalog=lambda: empty)),
    )
    assert ready() == "run:empty_skill_catalog"
