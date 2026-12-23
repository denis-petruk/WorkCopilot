"""Native advisory locks shared by every process using one app-data root."""

from __future__ import annotations

import fcntl
import os
import stat
import time
from pathlib import Path

from job_automation.infrastructure.storage.sqlite import private_directory
from job_automation.shared.errors import PersistenceError

_POLL_INTERVAL_S = 0.02


class Lease:
    """An acquired advisory lease; releasing twice is harmless."""

    def __init__(self, descriptor: int) -> None:
        self._descriptor: int | None = descriptor

    def release(self) -> None:
        descriptor, self._descriptor = self._descriptor, None
        if descriptor is not None:
            os.close(descriptor)  # closing releases the lock


class AdvisoryLock:
    """One exclusive, non-blocking advisory lock file for an app-data root."""

    def __init__(self, path: Path) -> None:
        self.path = path.absolute()

    def try_acquire(self) -> Lease | None:
        private_directory(self.path.parent)
        try:
            descriptor = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        except OSError:
            raise PersistenceError("lock:unsafe_lock_file") from None
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            os.close(descriptor)
            raise PersistenceError("lock:unsafe_lock_file")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(descriptor)
            return None
        return Lease(descriptor)

    def acquire(self, timeout_s: float) -> Lease | None:
        deadline = time.monotonic() + timeout_s
        while (lease := self.try_acquire()) is None and time.monotonic() < deadline:
            time.sleep(_POLL_INTERVAL_S)
        return lease
