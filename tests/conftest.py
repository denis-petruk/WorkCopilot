"""Suite-wide guard: tests never touch the owner's real app-data root."""

import pytest


@pytest.fixture(autouse=True)
def _isolated_app_data_root(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> None:
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path_factory.mktemp("app_data_root")))
