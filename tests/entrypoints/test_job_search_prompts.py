"""Job search CLI prompts and public names."""

from __future__ import annotations

import asyncio
import getpass
from pathlib import Path

import pytest

from job_automation.entrypoints import _job_search, app, bootstrap
from job_automation.infrastructure.secrets.credentials import KeyringStore
from tests.support.pipeline_fakes import QUERY


def test_tailor_builds_no_jobspy_adapter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "app"))

    def forbidden(**kwargs: object) -> None:
        raise AssertionError("JobSpy adapter built")

    monkeypatch.setattr(bootstrap, "JobSpyAdapter", forbidden)
    assert app.main(["tailor"]) == 1  # no saved search: a typed error, after the container was built
    assert "NoPreferencesError" in capsys.readouterr().err
    with pytest.raises(RuntimeError, match="tailor:search_unused"):
        asyncio.run(_job_search._NoSearch().search(QUERY))


def test_terminal_pause_uses_given_user(monkeypatch: pytest.MonkeyPatch) -> None:
    stored: dict[str, str] = {}
    prompts: list[str] = []

    def secret(prompt: str) -> str:
        prompts.append(prompt)
        return "app-password"

    monkeypatch.setattr(getpass, "getpass", secret)
    monkeypatch.setattr(KeyringStore, "set", lambda self, key, value: stored.__setitem__(key, value))
    assert asyncio.run(_job_search._terminal_pause("MAIL_AUTHORIZATION", user="me@example.test")) is True
    assert stored == {"job-automation:mail:me@example.test": "app-password"} and "me@example.test" in prompts[0]


def test_terminal_pause_empty_user_cancels(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stored: dict[str, str] = {}
    monkeypatch.setattr(KeyringStore, "set", lambda self, key, value: stored.__setitem__(key, value))
    monkeypatch.setattr(getpass, "getpass", lambda prompt: pytest.fail("asked for a password"))
    assert asyncio.run(_job_search._terminal_pause("MAIL_AUTHORIZATION", user="")) is False
    assert stored == {} and "mail:user_missing" in capsys.readouterr().err


def test_public_names() -> None:
    assert _job_search.ROLES == ("MODEL_EXTRACT", "MODEL_WRITER", "MODEL_FORM")
    from job_automation.entrypoints import _intake

    assert callable(_intake.read_file)
