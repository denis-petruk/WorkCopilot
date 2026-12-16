"""S23-02: the live sweep runs four suites in a fixed order through a metered, serialized port (no network)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import BaseModel

from job_automation.benchmarks import runner
from job_automation.infrastructure.locking.local_lock import AdvisoryLock
from job_automation.shared.llm import (
    LLMError,
    LLMPort,
    LLMPriority,
    LLMRequest,
    LLMResult,
    UsageSnapshot,
)

SETTINGS = SimpleNamespace(model_extract="m-extract", model_writer="m-writer", model_form="m-form")
ORDER = ["16-extraction", "02-match", "03-tailor", "04-forms"]
CALLS_PER_SUITE = 3
STEP_S = 0.25  # exact in binary: each metered call spans one clock step = 250.0 ms


class _Answer(BaseModel):
    ok: bool = True


class _FakePort:
    """Reports fixed usage per call and tracks how many calls are in flight."""

    def __init__(self, role: str, log: dict[str, Any]) -> None:
        self.role, self.log = role, log

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        log = self.log
        if log.get("raise_on_suite") == log["current"]:
            log["calls_after_error"] = log.get("calls_after_error", 0) + (1 if log.get("errored") else 0)
            log["errored"] = True
            raise LLMError("llm:ollama_unreachable")
        log["inflight"] += 1
        log["max_inflight"] = max(log["max_inflight"], log["inflight"])
        await asyncio.sleep(0)
        log["inflight"] -= 1
        log["calls"] += 1
        usage = UsageSnapshot(calls=1, prompt_tokens=100, completion_tokens=20)
        return LLMResult(request_id=request.request_id, parsed=schema(), model_name="fake", usage=usage)


def _request(role: str) -> LLMRequest:
    return LLMRequest.model_validate({
        "request_id": "r1", "prompt": "p", "schema_name": "Answer", "model_role": role,
        "priority": LLMPriority.ANALYZER, "max_tokens": 8, "timeout_s": 5.0,
    })


def _fake_suite_payload(log: dict[str, Any], accuracy: float) -> Callable[..., dict[str, Any]]:
    def payload(stage: str, cases: object, *, live: bool = False) -> dict[str, Any]:
        log["current"] = stage
        log["suites"].append(stage)
        module, _pv, acc_key, calls_key, _det, _gate, live_pair = runner.STAGES[stage]
        assert live_pair is not None
        stub, role = live_pair
        port = getattr(runner._module(module), stub)({})

        async def drive() -> None:
            await asyncio.gather(*(port.invoke(_request(role), _Answer) for _ in range(CALLS_PER_SUITE)))

        asyncio.run(drive())
        held = {acc_key: accuracy, calls_key: float(CALLS_PER_SUITE), "p50_ms": 1.0}
        totals = {"accuracy": accuracy, "calls_per_item": float(CALLS_PER_SUITE), "p50_ms": 1.0, "gate_passed": True}
        return {
            "suite": stage, "model": "ollama" if live else "recorded-fake", "prompt_version": "pv-" + stage,
            "totals": totals, "cases": [], "tuning": held, "held_out": held,
        }  # fmt: skip

    return payload


@pytest.fixture
def sweep(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    root = tmp_path / "repo"
    root.mkdir()
    monkeypatch.setattr(runner, "_ROOT", root)
    monkeypatch.setattr(runner, "_git", lambda *a, cwd=root: SimpleNamespace(returncode=1, stdout="", stderr=""))
    log: dict[str, Any] = {"suites": [], "calls": 0, "inflight": 0, "max_inflight": 0, "current": None, "built": []}
    monkeypatch.setattr(runner, "_suite_payload", _fake_suite_payload(log, 0.9))

    def make_port(role: str) -> LLMPort:
        log["built"].append(role)
        return _FakePort(role, log)

    ticks = iter(i * STEP_S for i in range(10_000))
    return SimpleNamespace(
        root=root, log=log, make_port=make_port, save=tmp_path / "out",
        run=lambda **kw: runner.run_live_sweep(
            SETTINGS, tmp_path / "out", make_port=kw.get("make_port", make_port),
            lock=AdvisoryLock(tmp_path / "llm" / "inference.lock"), clock=lambda: next(ticks)
        ),
    )


def _baseline(root: Path, suite: str, accuracy: float, calls: float) -> None:
    path = root / "benchmarks" / suite / "results.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"totals": {"accuracy": accuracy, "calls_per_item": calls}}), encoding="utf-8")


def test_live_sweep_runs_four_suites_in_order(sweep: SimpleNamespace) -> None:  # S23-02
    report = sweep.run()
    assert sweep.log["suites"] == ORDER
    assert [row.suite for row in report.rows] == ORDER
    assert sweep.log["max_inflight"] == 1
    assert sorted(p.name for p in sweep.save.iterdir()) == sorted([f"{s}.json" for s in ORDER] + ["live-sweep.md"])
    doc = json.loads((sweep.save / "02-match.json").read_text(encoding="utf-8"))
    assert doc["sweep"]["model"] == "m-extract"
    assert doc["sweep"]["role"] == "MODEL_EXTRACT"
    assert doc["model"] == "ollama"
    assert report.ok


def test_live_sweep_summary_tokens_latency(sweep: SimpleNamespace) -> None:  # S23-02
    report = sweep.run()
    row = report.rows[0]
    assert (row.prompt_tokens, row.completion_tokens) == (100 * CALLS_PER_SUITE, 20 * CALLS_PER_SUITE)
    assert row.p50_ms == 250.0
    assert row.calls_per_item == float(CALLS_PER_SUITE)
    assert row.accuracy == 0.9
    assert row.status == "PASS"
    text = (sweep.save / "live-sweep.md").read_text(encoding="utf-8")
    assert "| suite | prompt_version | model | accuracy | Δ acc | calls/item | Δ calls | p50 ms |" in text
    version = runner._prompt_version("16-extraction")
    assert f"| 16-extraction | {version} | m-extract | 0.9 | n/a | 3 | n/a | 250 | 300 | 60 | PASS |" in text


def test_live_sweep_delta_vs_offline_baseline(sweep: SimpleNamespace) -> None:  # S23-02
    _baseline(sweep.root, "02-match", 0.80, 2.0)
    report = sweep.run()
    by_suite = {row.suite: row for row in report.rows}
    assert by_suite["02-match"].accuracy_delta == pytest.approx(0.10)
    assert by_suite["02-match"].calls_delta == pytest.approx(1.0)
    assert by_suite["03-tailor"].accuracy_delta is None  # baseline missing
    text = (sweep.save / "live-sweep.md").read_text(encoding="utf-8")
    match_line = next(line for line in text.splitlines() if line.startswith("| 02-match"))
    assert "+0.10" in match_line
    assert "+1.00" in match_line
    tailor_line = next(line for line in text.splitlines() if line.startswith("| 03-tailor"))
    assert "n/a" in tailor_line


def test_live_sweep_suite_error_stops_and_reports(sweep: SimpleNamespace) -> None:  # S23-02
    sweep.log["raise_on_suite"] = "02-match"
    report = sweep.run()
    assert report.ok is False
    assert [row.status for row in report.rows] == ["PASS", "ERROR", "SKIPPED", "SKIPPED"]
    assert report.rows[1].error_code == "llm:ollama_unreachable"
    assert sweep.log["suites"] == ["16-extraction", "02-match"]  # no suite runs after the error
    assert (sweep.save / "16-extraction.json").exists()
    assert not (sweep.save / "03-tailor.json").exists()
    text = (sweep.save / "live-sweep.md").read_text(encoding="utf-8")
    assert text.count("ERROR") == 1
    assert "llm:ollama_unreachable" in text
    assert text.count("SKIPPED") == 2


def test_live_sweep_restores_offline_stubs(sweep: SimpleNamespace) -> None:  # S23-02
    def stubs() -> dict[str, object]:
        return {s: getattr(runner._module(runner.STAGES[s][0]), (runner.STAGES[s][6] or ("", ""))[0]) for s in ORDER}

    before = stubs()
    sweep.run()
    after = stubs()
    assert after == before
