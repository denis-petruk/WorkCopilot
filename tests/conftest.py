"""Suite-wide guards: tests never touch the owner's real data or the checkout's run diary, and never wait for a pace."""

import pytest

from job_automation.shared import llm_retry


@pytest.fixture(autouse=True)
def _isolated_app_data_root(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> None:
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path_factory.mktemp("app_data_root")))
    monkeypatch.setenv("JOB_AGENT_RUN_DIARY_DIR", str(tmp_path_factory.mktemp("run_diary")))


@pytest.fixture(autouse=True)
def _no_pace(monkeypatch: pytest.MonkeyPatch) -> None:
    """Requests of a test go to a stand-in, so nothing waits for the provider's limit per minute."""
    async def at_once(seconds: float) -> None:
        return None

    monkeypatch.setattr(llm_retry, "_wait_turn", at_once)
