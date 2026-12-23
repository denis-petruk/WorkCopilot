"""S37-03: `load` reports a typed failure as one code line on stderr, never a traceback."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import NoReturn

import pytest

from job_automation.entrypoints import app
from job_automation.shared.errors import DomainError
from job_automation.shared.llm import LLMError


def _resume(tmp_path: Path) -> Path:
    path = tmp_path / "resume.txt"
    path.write_text("Synthetic resume text", encoding="utf-8")
    return path


def _raise(error: Exception) -> Callable[..., NoReturn]:
    def load(*args: object, **kwargs: object) -> NoReturn:
        raise error

    return load


@pytest.mark.parametrize("error", [DomainError("resume:invalid_structure"),
                                   LLMError("resume:output_limit_reached")])  # fmt: skip
def test_a_typed_load_error_prints_its_code_only(
    error: Exception, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "application"))
    monkeypatch.setenv("JOB_AGENT_NVIDIA_API_KEY", "synthetic-key")
    monkeypatch.setattr(app, "load_resume", _raise(error))
    assert app.main(["load", str(_resume(tmp_path))]) == 1
    capture = capsys.readouterr()
    assert capture.err == f"{error}\n" and "Traceback" not in capture.out + capture.err


def test_load_success_exits_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    from job_automation.candidate.domain.models import Candidate, PersonalInfo  # noqa: PLC0415

    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "application"))
    monkeypatch.setenv("JOB_AGENT_NVIDIA_API_KEY", "synthetic-key")
    candidate = Candidate(
        candidate_id="candidate-fixture", personal_info=PersonalInfo(first_name="Mina"), intake_status="ready"
    )
    monkeypatch.setattr(app, "load_resume", lambda *args, **kwargs: candidate)
    assert app.main(["load", str(_resume(tmp_path))]) == 0
    assert "Loaded and ready" in capsys.readouterr().out

    waiting = candidate.model_copy(update={"intake_status": "in_review"})
    monkeypatch.setattr(app, "load_resume", lambda *args, **kwargs: waiting)
    assert app.main(["load", str(_resume(tmp_path))]) == 0
    out = capsys.readouterr().out
    assert "Loaded and ready" not in out and "run `confirm`" in out


def test_load_without_a_key_reports_config_code_before_reading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "application"))
    for name in ("NVIDIA_API_KEY", "JOB_AGENT_NVIDIA_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(app, "load_resume", _raise(AssertionError("load_resume must not run without a key")))
    assert app.main(["load", str(_resume(tmp_path))]) == 2
    capture = capsys.readouterr()
    assert capture.err == "config:nvidia_api_key_required\n"
    assert "Traceback" not in capture.out + capture.err
