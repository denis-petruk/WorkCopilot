"""What `auto` refuses before any search or model call: a misspelt form site."""

from __future__ import annotations

from pathlib import Path

import pytest

from job_automation.entrypoints import app
from job_automation.infrastructure.llm.http_chat import NvidiaLLMAdapter
from job_automation.infrastructure.search.greenhouse import GreenhouseAdapter
from tests.support.offline import seeded_database


def test_a_misspelt_form_site_stops_auto_before_search(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:  # S35-01: a typo is refused, not ignored
    calls: list[str] = []

    async def search(self: object, request: object) -> None:
        calls.append("search")

    async def invoke(self: object, request: object, schema: object) -> None:
        calls.append("llm")

    monkeypatch.setattr(GreenhouseAdapter, "search", search)
    monkeypatch.setattr(NvidiaLLMAdapter, "invoke", invoke)
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("NVIDIA_API_KEY", "synthetic")
    monkeypatch.setenv("RUN_FORM_SITES", "greenhous")
    (tmp_path / "data").mkdir(mode=0o700)
    seeded_database(tmp_path / "data")

    assert app.main(["auto"]) == 2
    assert "config:form_site_invalid" in capsys.readouterr().out and calls == []
