"""S45A-04 and the board default: an unset or empty env resolves to NVIDIA Build and the whole board catalog."""

from __future__ import annotations

from pathlib import Path

import pytest

from job_automation.entrypoints import app
from job_automation.entrypoints.config import AppSettings

_NAMES = ("LLM_PROVIDER", "JOB_AGENT_LLM_PROVIDER", "JOB_AGENT_GREENHOUSE_BOARDS", "JOB_AGENT_GREENHOUSE_CONCURRENCY")


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> pytest.MonkeyPatch:
    monkeypatch.chdir(tmp_path)  # no ./.env here; settings never read the project .env (only __main__ loads it)
    for name in _NAMES:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


@pytest.mark.parametrize("value", [None, ""])
def test_provider_default_is_nvidia(clean_env: pytest.MonkeyPatch, value: str | None) -> None:
    if value is not None:
        clean_env.setenv("LLM_PROVIDER", value)
        clean_env.setenv("JOB_AGENT_LLM_PROVIDER", value)
    assert AppSettings().llm_provider == "nvidia"
    assert app._settings_with_provider(None).llm_provider == "nvidia"


@pytest.mark.parametrize("provider", ["ollama", "groq"])
def test_provider_flag_overrides_default(clean_env: pytest.MonkeyPatch, provider: str) -> None:
    assert app._settings_with_provider(provider).llm_provider == provider
    assert app.build_parser().parse_args(["run", "--provider", provider]).provider == provider


@pytest.mark.parametrize("value", [None, ""])
def test_empty_board_setting_means_the_catalog(clean_env: pytest.MonkeyPatch, value: str | None) -> None:
    if value is not None:
        clean_env.setenv("JOB_AGENT_GREENHOUSE_BOARDS", value)
    settings = AppSettings()
    assert settings.greenhouse_boards is None and settings.greenhouse_concurrency == 8


def test_board_list_and_concurrency_bounds(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("JOB_AGENT_GREENHOUSE_BOARDS", "affirm,thanx")
    clean_env.setenv("JOB_AGENT_GREENHOUSE_CONCURRENCY", "32")
    settings = AppSettings()
    assert settings.greenhouse_boards == "affirm,thanx" and settings.greenhouse_concurrency == 32
    for bad in ("0", "33"):
        clean_env.setenv("JOB_AGENT_GREENHOUSE_CONCURRENCY", bad)
        with pytest.raises(ValueError):
            AppSettings()
