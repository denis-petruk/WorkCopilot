"""The application-site filter of a run, and the built ports' no-Submit flag (offline)."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path

import pytest

from job_automation.entrypoints import bootstrap
from job_automation.entrypoints.config import AppSettings
from job_automation.jobs.application.pipeline import run_pipeline
from tests.support.pipeline_fakes import FULL, _Fakes, posting


@pytest.mark.parametrize(("url", "filtered"), [("https://careers.icims.com/jobs/1", True),
                                               ("https://grnh.se/abc", False)])  # fmt: skip
def test_a_greenhouse_run_filters_by_apply_host(url: str, filtered: bool) -> None:  # S39-01
    fakes = _Fakes([posting("s39", FULL).model_copy(update={"apply_url": url})])
    ports = replace(fakes.ports(), form_sites=frozenset({"greenhouse"}))
    report = asyncio.run(run_pipeline(ports, max_requests=3, backoff=0.0))
    assert ([row.status for row in report.postings] == ["site_filtered"]) is filtered
    assert (not fakes.tailored) is filtered


def test_the_built_ports_never_submit(tmp_path: Path) -> None:  # S44B-03
    settings = AppSettings(app_data_root=tmp_path / "application")
    ports = bootstrap.build_pipeline_ports(
        settings, title="Developer", location="CA", form_sites=frozenset({"greenhouse"})
    )
    try:
        assert ports.no_submit is True and ports.form_sites == frozenset({"greenhouse"})
    finally:
        ports.close()
