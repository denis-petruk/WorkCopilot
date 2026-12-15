"""Native advisory locks shared by every process using one app-data root."""

from __future__ import annotations

import asyncio
import os
import stat
import sys
import time
from pathlib import Path
from types import TracebackType
from typing import Protocol

from pydantic import BaseModel

from job_automation.infrastructure.storage.sqlite import private_directory
from job_automation.shared.errors import PersistenceError
from job_automation.shared.llm import (
    LLMPort,
    LLMRequest,
    LLMResult,
    LLMTimeout,
    LLMToolPort,
    LLMToolRequest,
    LLMToolResponse,
)

if sys.platform != "win32":  # pragma: no cover - POSIX
    import fcntl

_POLL_INTERVAL_S = 0.02


class Lease(Protocol):
    """An acquired advisory lease; releasing twice is harmless."""

    def release(self) -> None: ...


class _LockLease:
    __slots__ = ("_descriptor",)

    def __init__(self, descriptor: int) -> None:
        self._descriptor: int | None = descriptor

    def release(self) -> None:
        descriptor, self._descriptor = self._descriptor, None
        if descriptor is None:
            return
        try:
            _unlock(descriptor)
        finally:
            os.close(descriptor)

    def __enter__(self) -> _LockLease:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.release()


def _try_lock(descriptor: int) -> bool:
    if sys.platform == "win32":  # pragma: no cover - Windows
        import msvcrt

        try:
            msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True
    try:  # pragma: no cover - POSIX
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def _unlock(descriptor: int) -> None:
    if sys.platform == "win32":  # pragma: no cover - Windows
        import msvcrt

        try:
            msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
        except OSError:
            return
        return
    fcntl.flock(descriptor, fcntl.LOCK_UN)


class AdvisoryLock:
    """One exclusive, non-blocking advisory lock file for an app-data root."""

    def __init__(self, path: Path) -> None:
        self.path = path.absolute()

    def _open(self) -> int:
        private_directory(self.path.parent)
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(self.path, flags, 0o600)
        except OSError:
            raise PersistenceError("lock:unsafe_lock_file") from None
        info = os.fstat(descriptor)
        owned = not hasattr(os, "getuid") or info.st_uid == os.getuid()
        private = os.name == "nt" or info.st_mode & 0o077 == 0
        if not stat.S_ISREG(info.st_mode) or not owned or not private:
            os.close(descriptor)
            raise PersistenceError("lock:unsafe_lock_file")
        return descriptor

    def try_acquire(self) -> Lease | None:
        descriptor = self._open()
        if not _try_lock(descriptor):
            os.close(descriptor)
            return None
        return _LockLease(descriptor)

    def acquire(self, timeout_s: float) -> Lease | None:
        deadline = time.monotonic() + max(0.0, timeout_s)
        while True:
            lease = self.try_acquire()
            if lease is not None:
                return lease
            if time.monotonic() >= deadline:
                return None
            time.sleep(_POLL_INTERVAL_S)


async def acquire_async(lock: AdvisoryLock, timeout_s: float) -> Lease | None:
    deadline = time.monotonic() + max(0.0, timeout_s)
    while True:
        lease = lock.try_acquire()
        if lease is not None:
            return lease
        if time.monotonic() >= deadline:
            return None
        await asyncio.sleep(_POLL_INTERVAL_S)


class SerializedLLMPort(LLMPort, LLMToolPort):
    """Serialize app-issued model calls across intake, skills and jobs for one data root."""

    def __init__(
        self,
        inner: LLMPort | LLMToolPort,
        lock: AdvisoryLock,
        *,
        default_timeout_s: float = 180.0,
    ) -> None:
        self._inner = inner
        self._lock = lock
        self._default_timeout_s = float(default_timeout_s)

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        lease = await acquire_async(self._lock, request.timeout_s)
        if lease is None:
            raise LLMTimeout("llm:inference_slot_busy")
        try:
            return await self._inner.invoke(request, schema)  # type: ignore[union-attr]
        finally:
            lease.release()

    def invoke_tools(self, request: LLMToolRequest) -> LLMToolResponse:
        if not isinstance(self._inner, LLMToolPort):
            raise TypeError(f"{type(self._inner).__name__} does not implement LLMToolPort")
        lease = self._lock.acquire(self._default_timeout_s)
        if lease is None:
            raise LLMTimeout("llm:inference_slot_busy")
        try:
            return self._inner.invoke_tools(request)
        finally:
            lease.release()


class AsyncSearchLease:
    """Adapt the synchronous advisory lock to the service's async lease port."""

    def __init__(self, lock: AdvisoryLock) -> None:
        self._lock = lock

    async def acquire(self, timeout_s: float) -> Lease | None:
        return await acquire_async(self._lock, timeout_s)


def job_locks(app_data_root: Path) -> tuple[AdvisoryLock, AdvisoryLock]:
    """Return the search and shared-inference locks for one app-data root."""
    return (
        AdvisoryLock(app_data_root / "jobs" / "search.lock"),
        AdvisoryLock(app_data_root / "llm" / "inference.lock"),
    )


__all__ = [
    "AdvisoryLock",
    "AsyncSearchLease",
    "Lease",
    "SerializedLLMPort",
    "acquire_async",
    "job_locks",
]
