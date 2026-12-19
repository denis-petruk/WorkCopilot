"""Offline source inventory check."""

from __future__ import annotations

import json

import pytest

from job_automation.entrypoints import app


def test_sources_inventory_is_offline_and_lists_only_greenhouse(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    def block(*args: object, **kwargs: object) -> None:
        raise AssertionError("source inventory opened local state or network")

    monkeypatch.setattr("job_automation.entrypoints._job_search.AppSettings", block)
    monkeypatch.setattr("job_automation.entrypoints._job_search.build_job_search_container", block)
    assert app.main(["sources"]) == 0
    inventory = json.loads(capsys.readouterr().out)
    assert inventory["sources"] == [{"source": "greenhouse", "discovery": "public_api_start"}]
    assert "No live checks were run" in inventory["note"]
