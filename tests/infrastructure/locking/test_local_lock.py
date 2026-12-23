"""Offline verification of the advisory locks and the shared inference slot."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import BaseModel

from job_automation.infrastructure.locking.local_lock import AdvisoryLock, SerializedLLMPort
from job_automation.shared.errors import PersistenceError
from job_automation.shared.ids import RequestId
from job_automation.shared.llm import (
    LLMMessage,
    LLMPriority,
    LLMRequest,
    LLMResult,
    LLMTimeout,
    UsageSnapshot,
)

_CHILD = (
    "import sys; from pathlib import Path\n"
    "from job_automation.infrastructure.locking.local_lock import AdvisoryLock\n"
    "print('free' if AdvisoryLock(Path(sys.argv[1])).try_acquire() else 'busy')\n"
)


class _Dummy(BaseModel):
    ok: bool = True


class _Port:
    active = most = calls = 0

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        self.active, self.calls = self.active + 1, self.calls + 1
        self.most = max(self.most, self.active)
        await asyncio.sleep(0.05)
        self.active -= 1
        return LLMResult(request_id=request.request_id, parsed=_Dummy(), model_name="fake", usage=UsageSnapshot())


def _request(timeout_s: float = 1.0) -> LLMRequest:
    return LLMRequest(
        request_id=RequestId("req-1"), messages=(LLMMessage(role="user", content="p"),), model_role="MODEL_EXTRACT",
        schema_name="JobRequirements",
        priority=LLMPriority.APPLICATION, max_tokens=10, timeout_s=timeout_s,
    )


def _child(lock_path: Path) -> str:
    """What another process, with this interpreter's import path, sees."""
    return subprocess.run(
        [sys.executable, "-c", _CHILD, str(lock_path)], capture_output=True, text=True, check=True,
        env={"PYTHONPATH": ":".join(sys.path)},
    ).stdout.strip()


def test_the_lock_is_exclusive_across_objects_and_processes(tmp_path: Path) -> None:
    path = tmp_path / "llm" / "inference.lock"
    lease = AdvisoryLock(path).try_acquire()
    assert lease is not None
    assert AdvisoryLock(path).try_acquire() is None and AdvisoryLock(path).acquire(0.05) is None
    assert _child(path) == "busy"
    lease.release()
    lease.release()
    assert _child(path) == "free"


@pytest.mark.parametrize("unsafe", ["shared", "symlink"])
def test_an_unsafe_lock_file_is_refused(tmp_path: Path, unsafe: str) -> None:
    path = tmp_path / "run.lock"
    if unsafe == "symlink":
        path.symlink_to(tmp_path / "elsewhere")
    else:
        path.touch()
        path.chmod(0o644)
    with pytest.raises(PersistenceError, match="lock:unsafe_lock_file"):
        AdvisoryLock(path).try_acquire()


def test_serialized_port_runs_one_call_at_a_time_and_a_cancelled_wait_holds_nothing(tmp_path: Path) -> None:
    inner, lock = _Port(), AdvisoryLock(tmp_path / "llm" / "inference.lock")
    port = SerializedLLMPort(inner, lock)

    async def scenario() -> None:
        await asyncio.gather(*(port.invoke(_request(), _Dummy) for _ in range(4)))
        held = lock.try_acquire()
        assert held is not None
        with pytest.raises(LLMTimeout):
            await port.invoke(_request(timeout_s=0.05), _Dummy)
        waiting = asyncio.create_task(port.invoke(_request(timeout_s=30.0), _Dummy))
        await asyncio.sleep(0.05)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        held.release()
        await port.invoke(_request(timeout_s=0.1), _Dummy)

    asyncio.run(scenario())
    assert (inner.calls, inner.most) == (5, 1)
