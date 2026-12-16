"""S23-02/S23-03: `bench all --live` CLI path: fail-closed preflight and save-dir checks (no network)."""

from __future__ import annotations

import argparse
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from job_automation.benchmarks import runner
from job_automation.shared.llm import LLMError, LLMPort


def _args(*argv: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    runner.add_arguments(parser)
    return parser.parse_args(["all", *argv])


def _settings(tmp_path: Path, **models: str) -> SimpleNamespace:
    base = {"model_extract": "m-e", "model_writer": "m-w", "model_form": "m-f"}
    return SimpleNamespace(**{**base, **models}, app_data_root=tmp_path / "data")


def _live_preflight(settings: Any) -> str | None:
    """Same gate the dispatcher wires from app.py (kept local: benchmarks tests may not import entrypoints)."""
    from job_automation.entrypoints import app

    return app._live_bench_preflight(settings)


@pytest.fixture
def builds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state: dict[str, Any] = {"built": [], "suites": [], "raise_on": None, "in_git": False}
    def fake_git(*a: str, cwd: Path = tmp_path) -> SimpleNamespace:
        return SimpleNamespace(returncode=0, stdout="true" if state["in_git"] else "false", stderr="")

    monkeypatch.setattr(runner, "_git", fake_git)

    def payload(stage: str, cases: object, *, live: bool = False) -> dict[str, Any]:
        state["suites"].append(stage)
        if state["raise_on"] == stage:
            raise LLMError("llm:ollama_unreachable")
        _m, _pv, acc, calls, *_ = runner.STAGES[stage]
        held = {acc: 0.9, calls: 1.0, "p50_ms": 1.0}
        totals = {"gate_passed": True}
        return {"suite": stage, "model": "ollama", "totals": totals, "cases": [], "tuning": held, "held_out": held}

    monkeypatch.setattr(runner, "_suite_payload", payload)

    def make_port(role: str) -> LLMPort:
        state["built"].append(role)
        return SimpleNamespace()  # faked suites never invoke it

    state["make_port"] = make_port
    return state


def test_bench_all_live_rejects_update_docs(
    builds: dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = _args("--live", "--update-docs")
    code = runner._bench_all_live(args, _settings(tmp_path), make_port=builds["make_port"])
    assert code == 2
    assert "bench:live_update_docs_rejected" in capsys.readouterr().err
    assert builds["built"] == [] and builds["suites"] == []


def test_live_sweep_save_dir_inside_git_refused(
    builds: dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    builds["in_git"] = True
    save = tmp_path / "in-repo"
    code = runner._bench_all_live(
        _args("--live", "--save-dir", str(save)), _settings(tmp_path), make_port=builds["make_port"]
    )
    assert code == 2
    assert "bench:save_dir_in_git" in capsys.readouterr().err
    assert builds["built"] == [] and builds["suites"] == []
    assert not save.exists() or list(save.iterdir()) == []


@pytest.mark.parametrize(
    ("field", "code"),
    [
        ("model_extract", "config:model_extract_unset"),
        ("model_writer", "config:model_writer_unset"),
        ("model_form", "config:model_form_unset"),
    ],
)
def test_live_preflight_unset_model_fails_closed(
    builds: dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str], field: str, code: str
) -> None:
    save = tmp_path / "out"
    save.mkdir()
    # D6/D18: gate = entrypoint preflight_live_bench, injected by the dispatcher (test_bench_dispatch_preflight.py)
    rc = runner._bench_all_live(
        _args("--live", "--save-dir", str(save)), _settings(tmp_path, **{field: ""}), make_port=builds["make_port"],
        preflight=_live_preflight,
    )
    assert rc == 2
    assert code in capsys.readouterr().err
    assert builds["built"] == [] and list(save.iterdir()) == []


def test_live_preflight_all_set_passes(builds: dict[str, Any], tmp_path: Path) -> None:
    save = tmp_path / "out"
    rc = runner._bench_all_live(
        _args("--live", "--save-dir", str(save)), _settings(tmp_path), make_port=builds["make_port"]
    )
    assert rc == 0
    assert builds["suites"] == list(runner.LIVE_SWEEP_SUITES)
    assert (save / "live-sweep.md").is_file()


def test_bench_all_live_exit_one_on_suite_error(builds: dict[str, Any], tmp_path: Path) -> None:
    builds["raise_on"] = "02-match"
    save = tmp_path / "out"
    rc = runner._bench_all_live(
        _args("--live", "--save-dir", str(save)), _settings(tmp_path), make_port=builds["make_port"]
    )
    assert rc == 1
    assert builds["suites"] == ["16-extraction", "02-match"]


def test_bench_all_live_default_save_dir_under_app_data_root(builds: dict[str, Any], tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    rc = runner._bench_all_live(_args("--live"), settings, make_port=builds["make_port"])
    assert rc == 0
    sweeps = list((settings.app_data_root / "bench-sweeps").iterdir())
    assert len(sweeps) == 1
    assert (sweeps[0] / "live-sweep.md").is_file()
    assert len(sweeps[0].name) == len("20260101T000000Z")


def test_bench_all_live_rerun_into_same_save_dir_refused(
    builds: dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    save = tmp_path / "out"
    args = _args("--live", "--save-dir", str(save))
    assert runner._bench_all_live(args, _settings(tmp_path), make_port=builds["make_port"]) == 0
    builds["built"].clear()
    capsys.readouterr()
    assert runner._bench_all_live(args, _settings(tmp_path), make_port=builds["make_port"]) == 2
    assert "bench:save_dir_not_empty" in capsys.readouterr().err
    assert builds["built"] == []
