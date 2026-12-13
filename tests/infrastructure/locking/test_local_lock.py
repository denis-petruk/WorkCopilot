"""Offline verification of the advisory locks and the shared inference slot."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from pydantic import BaseModel

from job_automation.infrastructure.locking.local_lock import (
    AdvisoryLock,
    AsyncSearchLease,
    SerializedLLMPort,
)
from job_automation.shared.ids import RequestId
from job_automation.shared.llm import (
    LLMPriority,
    LLMRequest,
    LLMResult,
    LLMTimeout,
    UsageSnapshot,
)

_SOURCE_ROOT = Path(__file__).resolve().parents[2] / "src"


class _Dummy(BaseModel):
    ok: bool = True


class _RecordingPort:
    def __init__(self, *, delay: float = 0.0) -> None:
        self.delay = delay
        self.active = 0
        self.max_active = 0
        self.calls = 0
        self.lock = threading.Lock()

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        with self.lock:
            self.active += 1
            self.calls += 1
            self.max_active = max(self.max_active, self.active)
        try:
            await asyncio.sleep(self.delay)
        finally:
            with self.lock:
                self.active -= 1
        return LLMResult(
            request_id=request.request_id,
            parsed=_Dummy(),
            model_name="fake",
            usage=UsageSnapshot(),
        )


def _request(timeout_s: float = 1.0) -> LLMRequest:
    return LLMRequest(
        request_id=RequestId("req-1"),
        prompt="p",
        schema_name="JobRequirements",
        model_role="MODEL_EXTRACT",
        priority=LLMPriority.APPLICATION,
        max_tokens=10,
        timeout_s=timeout_s,
    )


def test_advisory_lock_is_exclusive_and_released_cleanly(tmp_path: Path) -> None:
    first = AdvisoryLock(tmp_path / "jobs" / "search.lock")
    second = AdvisoryLock(tmp_path / "jobs" / "search.lock")
    lease = first.try_acquire()
    assert lease is not None
    try:
        assert second.try_acquire() is None
        assert second.acquire(0.05) is None
    finally:
        lease.release()
    reacquired = second.try_acquire()
    assert reacquired is not None
    reacquired.release()


def _child_script(lock_path: Path) -> str:
    return (
        "import sys\n"
        "from pathlib import Path\n"
        "from job_automation.infrastructure.locking.local_lock import AdvisoryLock\n"
        f"lock = AdvisoryLock(Path({str(lock_path)!r}))\n"
        "lease = lock.try_acquire()\n"
        "print('free' if lease is not None else 'busy')\n"
        "lease.release() if lease is not None else None\n"
    )


def _run_child(lock_path: Path) -> str:
    environment = dict(os.environ)
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(_SOURCE_ROOT), environment.get("PYTHONPATH", "")) if part
    )
    completed = subprocess.run(
        [sys.executable, "-c", _child_script(lock_path)],
        capture_output=True,
        text=True,
        check=True,
        cwd=Path(__file__).resolve().parents[2],
        env=environment,
    )
    return completed.stdout.strip()


def test_lock_serializes_across_processes(tmp_path: Path) -> None:
    lock_path = tmp_path / "llm" / "inference.lock"
    lease = AdvisoryLock(lock_path).try_acquire()
    assert lease is not None
    try:
        assert _run_child(lock_path) == "busy"
    finally:
        lease.release()
    assert _run_child(lock_path) == "free"


def test_serialized_port_runs_one_call_at_a_time(tmp_path: Path) -> None:
    inner = _RecordingPort(delay=0.05)
    port = SerializedLLMPort(inner, AdvisoryLock(tmp_path / "llm" / "inference.lock"))

    async def run() -> None:
        await asyncio.gather(*(port.invoke(_request(), _Dummy) for _ in range(4)))

    asyncio.run(run())
    assert inner.calls == 4
    assert inner.max_active == 1


def test_serialized_port_times_out_when_the_slot_is_busy(tmp_path: Path) -> None:
    lock = AdvisoryLock(tmp_path / "llm" / "inference.lock")
    lease = lock.try_acquire()
    assert lease is not None
    port = SerializedLLMPort(_RecordingPort(), lock)
    try:
        with pytest.raises(LLMTimeout):
            asyncio.run(port.invoke(_request(timeout_s=0.05), _Dummy))
    finally:
        lease.release()


async def _cancel_wait(port: SerializedLLMPort) -> bool:
    task = asyncio.create_task(port.invoke(_request(timeout_s=30.0), _Dummy))
    await asyncio.sleep(0.05)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        return True
    return False


def test_cancelled_wait_leaves_the_slot_available(tmp_path: Path) -> None:
    lock = AdvisoryLock(tmp_path / "llm" / "inference.lock")
    lease = lock.try_acquire()
    assert lease is not None
    port = SerializedLLMPort(_RecordingPort(), lock)
    assert asyncio.run(_cancel_wait(port))
    lease.release()
    acquired = asyncio.run(AsyncSearchLease(lock).acquire(0.1))
    assert acquired is not None
    acquired.release()


def test_search_lease_is_immediate_and_exclusive(tmp_path: Path) -> None:
    lock = AdvisoryLock(tmp_path / "jobs" / "search.lock")
    first = asyncio.run(AsyncSearchLease(lock).acquire(0.0))
    assert first is not None
    try:
        assert asyncio.run(AsyncSearchLease(lock).acquire(0.0)) is None
    finally:
        first.release()
    reacquired = asyncio.run(AsyncSearchLease(lock).acquire(0.0))
    assert reacquired is not None
    reacquired.release()
