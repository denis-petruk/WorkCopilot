"""S35 S6: run's --form-site / --no-submit flags, RUN_FORM_SITES env, terminal site line (offline)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from job_automation.entrypoints import _job_search, app, bootstrap
from job_automation.entrypoints.config import AppSettings
from job_automation.jobs.application.pipeline import PostingOutcome, RunReport


def _block(*args: object, **kwargs: object) -> None:
    raise AssertionError("JobSpy or LLM reached before site validation")


def _capture(monkeypatch: pytest.MonkeyPatch, report: RunReport | None = None) -> dict[str, Any]:
    seen: dict[str, Any] = {}

    def build(settings: AppSettings, *, title: str, location: str, **inputs: Any) -> str:
        seen["inputs"] = inputs
        return "ports"

    async def run(ports: str, **limits: float) -> RunReport:
        return report or RunReport.model_validate(
            {"run_id": "run-1", "last_step": "search", "stopped": "after_tailoring", "next_step": "Next."}
        )

    monkeypatch.setattr(_job_search, "build_pipeline_ports", build)
    monkeypatch.setattr(_job_search, "run_pipeline", run)
    return seen


def test_site_filter_invalid_value_exits_2(  # S35-01 (failure)
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(_job_search, "build_pipeline_ports", _block)
    monkeypatch.setattr(_job_search, "run_pipeline", _block)
    monkeypatch.setattr(bootstrap, "build_pipeline_ports", _block)
    assert app.main(["run", "--no-form", "--form-site", "greenhous"]) == 2
    assert "config:form_site_invalid" in capsys.readouterr().err


def test_ats_kind_not_a_form_site_choice_cli(  # S39-01 (failure)
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(_job_search, "build_pipeline_ports", _block)
    monkeypatch.setattr(_job_search, "run_pipeline", _block)
    monkeypatch.setattr(bootstrap, "build_pipeline_ports", _block)
    assert app.main(["run", "--no-form", "--form-site", "ats"]) == 2
    assert "config:form_site_invalid" in capsys.readouterr().err


def _run_with_filter(url: str) -> Any:
    import asyncio
    from dataclasses import replace

    from job_automation.jobs.application.pipeline import run_pipeline
    from tests.support.pipeline_fakes import FULL, _Fakes, posting

    fakes = _Fakes([posting("s39", FULL).model_copy(update={"apply_url": url})])
    ports = replace(fakes.ports(), form_sites=frozenset({"greenhouse"}))
    report = asyncio.run(run_pipeline(ports, max_requests=3, backoff=0.0))
    return fakes, report


def test_greenhouse_run_filters_ats_host() -> None:  # S39-01 (failure)
    fakes, report = _run_with_filter("https://careers.icims.com/jobs/1")
    assert [row.status for row in report.postings] == ["site_filtered"]
    assert fakes.urls == [] and fakes.tailored == []


def test_run_grnh_posting_is_eligible() -> None:  # S39-01 (happy)
    _, report = _run_with_filter("https://grnh.se/abc")
    assert [row.status for row in report.postings] != ["site_filtered"]


def test_run_terminal_line_shows_site(  # S35-01 (happy)
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    posting = PostingOutcome.model_validate({"key": "k1", "last_step": "tailor", "form_site": "greenhouse"})
    report = RunReport.model_validate(
        {"run_id": "run-1", "last_step": "tailor", "stopped": "after_tailoring", "next_step": "Next.",
         "postings": (posting.model_dump(),)}
    )
    _capture(monkeypatch, report)
    assert app.main(["run", "--no-form", "--title", "Python Developer", "--location", "CA"]) == 0
    out = capsys.readouterr().out
    assert "site=greenhouse" in out


def test_form_site_flag_overrides_env(  # S35-01 (happy)
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("RUN_FORM_SITES", "indeed")
    seen = _capture(monkeypatch)
    assert app.main(["run", "--no-form", "--form-site", "greenhouse", "--form-site", "lever"]) == 0
    assert seen["inputs"]["form_sites"] == frozenset({"greenhouse", "lever"})


def test_no_submit_flag_reaches_run_inputs(  # S35-04 (happy)
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seen = _capture(monkeypatch)
    assert app.main(["run", "--no-form", "--no-submit"]) == 0
    assert seen["inputs"]["no_submit"] is True
    capsys.readouterr()
    settings = AppSettings(app_data_root=tmp_path / "application")
    ports = bootstrap.build_pipeline_ports(
        settings, title="Python Developer", location="CA", form_sites=frozenset({"greenhouse"}), no_submit=True
    )
    assert ports.no_submit is True
    assert ports.form_sites == frozenset({"greenhouse"})
    assert json.dumps(sorted(ports.form_sites or ())) == '["greenhouse"]'


class _Stop(Exception):
    pass


def _menu(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    seen: dict[str, Any] = {}

    def build(settings: AppSettings, **kwargs: Any) -> None:
        seen.update(kwargs)
        raise _Stop

    monkeypatch.setattr(app, "_active_candidate", lambda settings: object())
    monkeypatch.setattr(_job_search, "_unfinished_run", lambda settings: None)
    monkeypatch.setattr(app, "_load_state", lambda settings: {})
    monkeypatch.setattr(app, "_save_state", lambda settings, state: None)
    monkeypatch.setattr(app, "build_pipeline_ports", build)
    return seen


def test_menu_run_forwards_env_form_sites(  # S35-01 (happy): F1 menu path reads RUN_FORM_SITES
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("RUN_FORM_SITES", "greenhouse")
    seen = _menu(monkeypatch, tmp_path)
    answers = iter(["", "", "n"])
    with pytest.raises(_Stop):
        app._run_pipeline_interactive(AppSettings(), lambda _: next(answers))
    assert seen["form_sites"] == frozenset({"greenhouse"})


def test_menu_run_invalid_form_sites_returns_before_search(  # S35-01 (failure)
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("RUN_FORM_SITES", "greenhous")
    _menu(monkeypatch, tmp_path)
    answers = iter(["", "", "n"])
    app._run_pipeline_interactive(AppSettings(), lambda _: next(answers))
    assert "config:form_site_invalid" in capsys.readouterr().out


@pytest.mark.parametrize("value", ["0", "4", "-1", "1.5"])
@pytest.mark.parametrize("stop", ["--no-form", "--no-submit"])
def test_max_postings_requires_a_bounded_integer(monkeypatch: pytest.MonkeyPatch, value: str, stop: str) -> None:
    monkeypatch.setattr(_job_search, "build_pipeline_ports", _block)
    with pytest.raises(SystemExit) as exc:
        app.main(["run", stop, "--greenhouse-board", "example", "--max-postings", value])
    assert exc.value.code == 2


def test_bounded_form_run_reaches_the_form_stage_with_no_submit(  # S44B-03 (happy)
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("JOB_AGENT_MODEL_FORM", "fiction-form")
    seen = _capture(monkeypatch)
    attached: list[object] = []

    def attach(settings: AppSettings, pipeline: object, **kwargs: object) -> tuple[object, None]:
        attached.append(pipeline)
        return pipeline, None

    monkeypatch.setattr(_job_search, "attach_form_stage", attach)
    args = ["run", "--greenhouse-board", "example", "--title", "Developer", "--location", "CA",
            "--no-submit", "--max-postings", "2"]
    assert app.main(args) == 0
    assert seen["inputs"]["max_postings"] == 2 and seen["inputs"]["no_submit"] is True
    assert attached == ["ports"]


def test_bounded_ports_refuse_a_submitting_run(tmp_path: Path) -> None:  # S44B-03 (defense in depth)
    root = tmp_path / "untouched"
    with pytest.raises(ValueError, match="invalid_document_run"):
        bootstrap.build_pipeline_ports(
            AppSettings(app_data_root=root), title="Developer", location="CA",
            greenhouse_board="example", max_postings=1, no_submit=False,
        )
    assert not root.exists()
