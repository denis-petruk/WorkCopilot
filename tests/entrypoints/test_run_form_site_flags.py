"""S35 S6: run's --form-site / --no-submit flags, RUN_FORM_SITES env, terminal site line (offline)."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from job_automation.entrypoints import _job_search, app, bootstrap
from job_automation.entrypoints.config import AppSettings
from job_automation.jobs.application.pipeline import RunReport, run_pipeline
from tests.support.pipeline_fakes import FULL, _Fakes, posting


def _block(*args: object, **kwargs: object) -> None:
    raise AssertionError("JobSpy or LLM reached before site validation")


class _Stop(Exception):
    pass


def _capture(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    seen: dict[str, Any] = {}

    def build(settings: AppSettings, *, title: str, location: str, **inputs: Any) -> str:
        seen["inputs"] = inputs
        return "ports"

    async def run(ports: str, **limits: float) -> RunReport:
        return RunReport.model_validate(
            {"run_id": "run-1", "last_step": "search", "stopped": "after_tailoring", "next_step": "Next."}
        )

    monkeypatch.setattr(_job_search, "build_pipeline_ports", build)
    monkeypatch.setattr(_job_search, "run_pipeline", run)
    return seen


@pytest.mark.parametrize("site", ["greenhous", "ats"])  # S35-01: a typo; S39-01: an ATS kind is not a choice
def test_an_unknown_form_site_exits_2(
    site: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(_job_search, "build_pipeline_ports", _block)
    monkeypatch.setattr(_job_search, "run_pipeline", _block)
    assert app.main(["run", "--no-form", "--form-site", site]) == 2
    assert "config:form_site_invalid" in capsys.readouterr().err


@pytest.mark.parametrize(("url", "filtered"), [("https://careers.icims.com/jobs/1", True),
                                               ("https://grnh.se/abc", False)])  # fmt: skip
def test_a_greenhouse_run_filters_by_apply_host(url: str, filtered: bool) -> None:  # S39-01
    fakes = _Fakes([posting("s39", FULL).model_copy(update={"apply_url": url})])
    ports = replace(fakes.ports(), form_sites=frozenset({"greenhouse"}))
    report = asyncio.run(run_pipeline(ports, max_requests=3, backoff=0.0))
    assert ([row.status for row in report.postings] == ["site_filtered"]) is filtered
    assert (not fakes.urls and not fakes.tailored) is filtered


def test_the_flags_override_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:  # S35-01, S35-04
    monkeypatch.setenv("RUN_FORM_SITES", "indeed")
    seen = _capture(monkeypatch)
    sites = ["--form-site", "greenhouse", "--form-site", "lever"]
    assert app.main(["run", "--no-form", "--no-submit", *sites]) == 0
    assert seen["inputs"]["form_sites"] == frozenset({"greenhouse", "lever"}) and seen["inputs"]["no_submit"] is True


@pytest.mark.parametrize(("sites", "forwarded"), [("greenhouse", frozenset({"greenhouse"})), ("greenhous", None)])
def test_the_menu_run_reads_the_environment_sites(  # S35-01: F1 menu path reads RUN_FORM_SITES
    sites: str, forwarded: frozenset[str] | None, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("RUN_FORM_SITES", sites)
    seen: dict[str, Any] = {}

    def build(settings: AppSettings, **kwargs: Any) -> None:
        seen.update(kwargs)
        raise _Stop

    monkeypatch.setattr(app, "_active_candidate", lambda settings: object())
    monkeypatch.setattr(_job_search, "_unfinished_run", lambda settings: None)
    monkeypatch.setattr(app, "_load_state", lambda settings: {})
    monkeypatch.setattr(app, "_save_state", lambda settings, state: None)
    monkeypatch.setattr(app, "build_pipeline_ports", build)
    answers = iter(["", "", "n"])
    if forwarded:
        with pytest.raises(_Stop):
            app._run_pipeline_interactive(AppSettings(), lambda _: next(answers))
        assert seen["form_sites"] == forwarded
    else:
        app._run_pipeline_interactive(AppSettings(), lambda _: next(answers))
        assert "config:form_site_invalid" in capsys.readouterr().out and not seen


@pytest.mark.parametrize("value", ["0", "4", "-1", "1.5"])
def test_max_postings_requires_a_bounded_integer(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setattr(_job_search, "build_pipeline_ports", _block)
    with pytest.raises(SystemExit) as exc:
        app.main(["run", "--no-form", "--greenhouse-board", "example", "--max-postings", value])
    assert exc.value.code == 2


def test_a_bounded_form_run_reaches_the_form_stage_with_no_submit(monkeypatch: pytest.MonkeyPatch) -> None:  # S44B-03
    monkeypatch.setenv("JOB_AGENT_MODEL_FORM", "fiction-form")
    seen = _capture(monkeypatch)
    attached: list[object] = []

    def attach(settings: AppSettings, pipeline: object, **kwargs: object) -> tuple[object, None]:
        attached.append(pipeline)
        return pipeline, None

    monkeypatch.setattr(_job_search, "attach_form_stage", attach)
    args = ["run", "--greenhouse-board", "example", "--title", "Developer", "--location", "CA",
            "--no-submit", "--max-postings", "2"]  # fmt: skip
    assert app.main(args) == 0
    assert seen["inputs"]["max_postings"] == 2 and seen["inputs"]["no_submit"] is True
    assert attached == ["ports"]


def test_the_built_ports_carry_no_submit_and_a_bounded_run_cannot_submit(tmp_path: Path) -> None:  # S44B-03
    settings = AppSettings(app_data_root=tmp_path / "application")
    build = partial(bootstrap.build_pipeline_ports, settings, title="Developer", location="CA")
    with pytest.raises(ValueError, match="invalid_document_run"):
        build(greenhouse_board="example", max_postings=1, no_submit=False)
    assert not settings.app_data_root.exists()
    ports = build(form_sites=frozenset({"greenhouse"}), no_submit=True)
    assert ports.no_submit is True and ports.form_sites == frozenset({"greenhouse"})
