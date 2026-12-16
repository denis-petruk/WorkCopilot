"""D6 / S23-03: `bench all --live` dispatch runs the entrypoint preflight before any port build.

The runner keeps no copy of the model-set rule; the gate is ``preflight_live_bench`` wired from ``app.main``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from job_automation.benchmarks import runner
from job_automation.entrypoints import app
from job_automation.entrypoints.config import PreflightError


@pytest.fixture
def state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "data"))
    seen: dict[str, Any] = {"built": [], "swept": [], "data": tmp_path / "data"}

    def fake_port(*args: object, **kwargs: object) -> object:
        seen["built"].append(args)
        return object()

    def fake_sweep(*args: object, **kwargs: object) -> None:
        seen["swept"].append(args)
        raise AssertionError("sweep must not start after a failed preflight")

    monkeypatch.setattr(runner, "_ollama_port", fake_port)
    monkeypatch.setattr(runner, "run_live_sweep", fake_sweep)
    return seen


def test_bench_all_live_dispatch_calls_entrypoint_preflight_first(
    monkeypatch: pytest.MonkeyPatch, state: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse(settings: object) -> None:
        raise PreflightError("config:model_writer_unset")

    monkeypatch.setattr(app, "preflight_live_bench", refuse)
    assert app.main(["bench", "all", "--live"]) == 2
    assert "config:model_writer_unset" in capsys.readouterr().err
    assert state["built"] == [] and state["swept"] == []
    assert not (state["data"] / "bench-sweeps").exists()


def test_bench_all_live_dispatch_real_preflight_blank_writer_fails_closed(
    monkeypatch: pytest.MonkeyPatch, state: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("JOB_AGENT_MODEL_WRITER", "  ")
    monkeypatch.setenv("JOB_AGENT_MODEL_FORM", "m-f")
    assert app.main(["bench", "all", "--live"]) == 2
    assert "config:model_writer_unset" in capsys.readouterr().err
    assert state["built"] == [] and state["swept"] == []


def test_runner_has_no_duplicate_model_gate() -> None:
    assert not hasattr(runner, "_unset_model_code")
