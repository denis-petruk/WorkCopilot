"""`run` goes through the bounded pipeline; building its ports makes no network call (S11-09)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from job_automation.candidate.application.service import utc_now
from job_automation.entrypoints import _job_search, app, bootstrap
from job_automation.entrypoints.config import AppSettings
from job_automation.jobs.application.pipeline import PipelinePorts, RunReport
from job_automation.jobs.domain.policies import CandidateBackground


def _report(stopped: str) -> RunReport:
    return RunReport.model_validate(
        {"run_id": "run-1", "last_step": "search", "stopped": stopped, "next_step": "Next."}
    )


@pytest.mark.parametrize(("stopped", "code"), [("after_tailoring", 0), ("error", 1)])
def test_run_calls_the_pipeline(
    stopped: str, code: int, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:  # S11-09
    seen: dict[str, Any] = {}

    def build(settings: AppSettings, *, title: str, location: str) -> str:
        seen["build"] = (title, location)
        return "ports"

    async def run(ports: str, **limits: float) -> RunReport:
        seen["run"] = ports
        return _report(stopped)

    monkeypatch.setattr(_job_search, "build_pipeline_ports", build)
    monkeypatch.setattr(_job_search, "run_pipeline", run)
    assert app.main(["run", "--no-form", "--title", "Python Developer", "--location", "CA"]) == code
    assert (seen["build"], seen["run"]) == (("Python Developer", "CA"), "ports")
    printed = json.loads(capsys.readouterr().out)
    assert printed["stopped"] == stopped and printed["report"].endswith("run-1/report.json")


@pytest.mark.parametrize(("setting", "expected"), [(20, 5), (None, 3), (2, 2)])
def test_run_max_postings_is_capped_at_five(tmp_path: Path, setting: int | None, expected: int) -> None:  # D19
    settings = AppSettings(app_data_root=tmp_path / "application", run_max_postings=setting)
    ports = bootstrap.build_pipeline_ports(settings, title="Python Developer", location="CA")
    assert ports.run_max_postings == expected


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


def test_run_command_wires_background(tmp_path: Path) -> None:  # S28-07
    ports = bootstrap.build_pipeline_ports(AppSettings(app_data_root=tmp_path), title="Dev", location="CA")
    assert ports.background is not None


def test_candidate_background_without_candidate() -> None:  # S28-02
    background = bootstrap._candidate_background(
        cast(Any, SimpleNamespace(get_active_candidate=lambda: None)), utc_now
    )
    assert background() == CandidateBackground(None, ())
