"""Phase 3: zero-arg web_main, port validation, test-lane banner, lazy imports, logging, and lifespan shutdown."""

from __future__ import annotations

import asyncio
import logging
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

import presentation.web_api as web_api
from presentation.redaction import SecretRedactionFilter
from presentation.run_manager import RunManager
from presentation.web_contracts import RunRequest


def test_web_main_zero_arg_binds_loopback_and_configures_logging(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import uvicorn

    calls: list[tuple[object, str, int]] = []
    logging_calls: list[bool] = []
    monkeypatch.delenv("JOB_AGENT_WEB_PORT", raising=False)
    monkeypatch.delenv("JOB_AGENT_TEST_LANE", raising=False)
    monkeypatch.setattr(web_api, "configure_logging", lambda: logging_calls.append(True))
    monkeypatch.setattr(uvicorn, "run", lambda app, host, port, **kwargs: calls.append((app, host, port)))
    monkeypatch.setattr("presentation.composition.build_web_app", lambda **_: object())

    assert web_api.web_main([]) == 0
    assert logging_calls == [True]
    assert len(calls) == 1
    assert calls[0][1:] == ("127.0.0.1", 8765)
    assert "http://127.0.0.1:8765" in capsys.readouterr().out


@pytest.mark.parametrize("raw_port,expected", [("", 8765), ("1", 1), ("9001", 9001), ("65535", 65535)])
def test_web_main_accepts_valid_port_bounds(
    monkeypatch: pytest.MonkeyPatch, raw_port: str, expected: int
) -> None:
    import uvicorn

    calls: list[tuple[object, str, int]] = []
    monkeypatch.setenv("JOB_AGENT_WEB_PORT", raw_port)
    monkeypatch.delenv("JOB_AGENT_TEST_LANE", raising=False)
    monkeypatch.setattr(uvicorn, "run", lambda app, host, port, **kwargs: calls.append((app, host, port)))
    monkeypatch.setattr("presentation.composition.build_web_app", lambda **_: object())

    assert web_api.web_main([]) == 0
    assert calls[0][1:] == ("127.0.0.1", expected)


@pytest.mark.parametrize("bad_port", ["0", "-1", "65536", "99999", "abc", "8765.5", "   "])
def test_web_main_rejects_invalid_port_without_binding(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], bad_port: str
) -> None:
    import uvicorn

    called: list[object] = []
    monkeypatch.setenv("JOB_AGENT_WEB_PORT", bad_port)
    monkeypatch.setattr(uvicorn, "run", lambda *args, **kwargs: called.append(args))

    assert web_api.web_main([]) == 2
    assert called == []
    assert "JOB_AGENT_WEB_PORT" in capsys.readouterr().err


def test_web_main_rejects_any_argv_without_binding(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import uvicorn

    called: list[object] = []
    monkeypatch.setattr(uvicorn, "run", lambda *args, **kwargs: called.append(args))

    assert web_api.web_main(["--port", "9000"]) == 2
    assert called == []
    assert "usage:" in capsys.readouterr().err


def test_web_main_prints_test_lane_banner_and_attaches_redaction_filter(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import uvicorn

    seen_test_lane: list[bool] = []
    monkeypatch.delenv("JOB_AGENT_WEB_PORT", raising=False)
    monkeypatch.setenv("JOB_AGENT_TEST_LANE", "1")
    monkeypatch.setattr(uvicorn, "run", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        "presentation.composition.build_web_app",
        lambda **kwargs: (seen_test_lane.append(bool(kwargs.get("test_lane"))), object())[1],
    )

    assert web_api.web_main([]) == 0
    assert seen_test_lane == [True]
    assert "TEST LANE" in capsys.readouterr().out
    assert any(isinstance(f, SecretRedactionFilter) for f in logging.getLogger().filters)


def test_importing_web_api_in_fresh_process_does_not_load_web_stack() -> None:
    script = (
        "import sys; import presentation.web_api; "
        "print('fastapi' in sys.modules, 'uvicorn' in sys.modules, 'starlette' in sys.modules)"
    )
    completed = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        cwd=str(Path(__file__).resolve().parents[1]),
        env={"PYTHONPATH": str((Path(__file__).resolve().parents[1] / "src").resolve())},
        check=True,
    )
    assert completed.stdout.strip() == "False False False"


def test_lifespan_shutdown_cancels_active_run_and_closes_browser(tmp_path: Path) -> None:
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4")

    class _Library:
        def list_available(self) -> list[Any]:
            return []

        def resolve(self, resume_id: str) -> Path | None:
            return resume if resume_id == "0123456789abcdef" else None

    class _Usage:
        calls = 0
        prompt_tokens = 0
        completion_tokens = 0

    class _LLM:
        def reset_usage(self) -> None:
            pass

        def usage_snapshot(self) -> _Usage:
            return _Usage()

    class _Browser:
        def __init__(self) -> None:
            self.closed = False

        async def close(self) -> None:
            self.closed = True

    browser = _Browser()

    class _HangingGraph:
        def __init__(self) -> None:
            self.browser = browser

        async def ainvoke(self, payload: Any, config: dict[str, Any]) -> dict[str, Any]:
            await asyncio.sleep(10)
            return {}

    manager = RunManager(
        graph_factory=lambda: _HangingGraph(),
        resume_library=_Library(),
        output_root=tmp_path / "output",
        llm=_LLM(),
    )
    dist = tmp_path / "dist"
    dist.mkdir()
    app = web_api.create_app(manager=manager, dist_dir=dist)

    async def scenario() -> None:
        async with app.router.lifespan_context(app):
            snap = await manager.start(RunRequest(resume_id="0123456789abcdef"))
            assert snap.status == "running"
            assert browser.closed is False
        assert browser.closed is True
        assert manager.snapshot(snap.run_id).status == "cancelled"

    asyncio.run(scenario())
