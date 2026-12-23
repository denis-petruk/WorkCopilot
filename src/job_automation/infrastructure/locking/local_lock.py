"""Native advisory locks shared by every process using one app-data root."""

from __future__ import annotations

import asyncio
import fcntl
import os
import stat
import time
from pathlib import Path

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


async def acquire_async(lock: AdvisoryLock, timeout_s: float) -> Lease | None:
    deadline = time.monotonic() + timeout_s
    while (lease := lock.try_acquire()) is None and time.monotonic() < deadline:
        await asyncio.sleep(_POLL_INTERVAL_S)
    return lease


class SerializedLLMPort(LLMPort, LLMToolPort):
    """Serialize app-issued model calls across intake, skills and jobs for one data root."""

    def __init__(self, inner: LLMPort | LLMToolPort, lock: AdvisoryLock, *, default_timeout_s: float = 180.0) -> None:
        self._inner = inner
        self._lock = lock
        self._default_timeout_s = default_timeout_s

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        lease = await acquire_async(self._lock, request.timeout_s)
        if lease is None:
            raise LLMTimeout("llm:inference_slot_busy")
        try:
            return await self._inner.invoke(request, schema)  # type: ignore[union-attr]  # a tool port has no invoke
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


def job_locks(app_data_root: Path) -> tuple[AdvisoryLock, AdvisoryLock]:
    """Return the search and shared-inference locks for one app-data root."""
    return (
        AdvisoryLock(app_data_root / "jobs" / "search.lock"),
        AdvisoryLock(app_data_root / "llm" / "inference.lock"),
    )
