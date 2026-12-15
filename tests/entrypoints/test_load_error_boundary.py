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


def test_load_domain_error_prints_code_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "application"))
    monkeypatch.setattr(app, "load_resume", _raise(DomainError("resume:invalid_structure")))
    assert app.main(["load", str(_resume(tmp_path))]) == 1
    capture = capsys.readouterr()
    assert capture.err == "resume:invalid_structure\n"
    assert "Traceback" not in capture.out + capture.err


def test_load_llm_error_prints_code_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "application"))
    monkeypatch.setattr(app, "load_resume", _raise(LLMError("resume:output_limit_reached")))
    assert app.main(["load", str(_resume(tmp_path))]) == 1
    capture = capsys.readouterr()
    assert capture.err == "resume:output_limit_reached\n"
    assert "Traceback" not in capture.out + capture.err


def test_load_success_exits_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    from job_automation.candidate.domain.models import Candidate, PersonalInfo  # noqa: PLC0415

    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "application"))
    candidate = Candidate(candidate_id="candidate-fixture", personal_info=PersonalInfo(first_name="Mina"))
    monkeypatch.setattr(app, "load_resume", lambda *args, **kwargs: candidate)
    assert app.main(["load", str(_resume(tmp_path))]) == 0
    assert "Loaded and ready" in capsys.readouterr().out
