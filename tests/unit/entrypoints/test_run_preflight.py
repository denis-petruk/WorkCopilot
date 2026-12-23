"""What `auto` refuses before any search or model call: no MODEL_FORM, or a misspelt form site."""

from __future__ import annotations

from pathlib import Path

import pytest

from job_automation.entrypoints import app
from job_automation.infrastructure.llm.ollama import OllamaLLMAdapter
from job_automation.infrastructure.search.greenhouse import GreenhouseAdapter
from tests.support.offline import seeded_database


@pytest.mark.parametrize(("name", "value", "code"), [
    ("MODEL_FORM", "", "config:model_form_unset"),
    ("RUN_FORM_SITES", "greenhous", "config:form_site_invalid"),  # S35-01: a typo is refused, not ignored
])  # fmt: skip
def test_a_bad_setting_stops_auto_before_search(
    name: str, value: str, code: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls: list[str] = []

    async def search(self: object, request: object) -> None:
        calls.append("search")

    async def invoke(self: object, request: object, schema: object) -> None:
        calls.append("llm")

    monkeypatch.setattr(GreenhouseAdapter, "search", search)
    monkeypatch.setattr(OllamaLLMAdapter, "invoke", invoke)
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("JOB_AGENT_LLM_PROVIDER", "ollama")  # MODEL_FORM is required only on Ollama (nvidia has one)
    monkeypatch.setenv("JOB_AGENT_MODEL_FORM", "fiction-form")
    monkeypatch.setenv("RUN_FORM_SITES" if name == "RUN_FORM_SITES" else f"JOB_AGENT_{name}", value)
    (tmp_path / "data").mkdir(mode=0o700)
    seeded_database(tmp_path / "data")

    assert app.main(["auto"]) == 2
    assert code in capsys.readouterr().out and calls == []
