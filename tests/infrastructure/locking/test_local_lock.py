"""Offline verification of the advisory locks."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from job_automation.infrastructure.locking.local_lock import AdvisoryLock
from job_automation.shared.errors import PersistenceError

_CHILD = (
    "import sys; from pathlib import Path\n"
    "from job_automation.infrastructure.locking.local_lock import AdvisoryLock\n"
    "print('free' if AdvisoryLock(Path(sys.argv[1])).try_acquire() else 'busy')\n"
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
