"""Local résumé bytes and a single persistent lock for import and cleanup."""

from __future__ import annotations

import hashlib
import os
import re
import stat
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from job_automation.candidate.domain.intake import PendingArtifact
from job_automation.infrastructure.locking.local_lock import AdvisoryLock
from job_automation.infrastructure.storage.sqlite import private_directory, require_private_file
from job_automation.shared.errors import PathTraversalError, PersistenceError

_MASTER = "artifacts/master"
_FILENAME = re.compile(r"(?P<id>art-[0-9a-f]{32})\.(?:pdf|docx|txt|md)")


def _artifact_name(rel_path: str, artifact_id: str | None = None) -> str:
    prefix, _, name = rel_path.rpartition("/")
    match = _FILENAME.fullmatch(name)
    if prefix != _MASTER or match is None or (artifact_id is not None and match["id"] != artifact_id):
        raise PathTraversalError("artifact:invalid_path")
    return name


def _file_stat(directory: int, name: str) -> os.stat_result | None:
    try:
        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return None
    require_private_file(info)
    return info


def _identity(info: os.stat_result) -> tuple[int, int]:
    """Which directory this is; it must be one only its owner can write."""
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise PathTraversalError("artifact:unsafe_directory")
    return info.st_dev, info.st_ino


class LocalFileArtifactStore:
    def __init__(self, app_data_root: Path, *, grace_seconds: int = 3600) -> None:
        raw = app_data_root.absolute()
        if ".." in raw.parts:
            raise PathTraversalError("artifact:unsafe_directory")
        self._root = raw.resolve()  # symlinks are refused below, so a symlinked data root must be resolved
        self._grace_seconds = grace_seconds
        for directory in (self._root, self._root / "artifacts", self._root / _MASTER):
            private_directory(directory)
        self._master_id = _identity((self._root / _MASTER).lstat())

    @contextmanager
    def _master(self) -> Iterator[int]:
        """The folder made at startup, held open: a swapped or linked path leads to another one and is refused."""
        try:
            directory = os.open(self._root / _MASTER, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError:
            raise PathTraversalError("artifact:unsafe_directory") from None
        try:
            if _identity(os.fstat(directory)) != self._master_id:
                raise PathTraversalError("artifact:unsafe_directory")
            yield directory
        except OSError:
            raise PersistenceError("artifact:filesystem_operation_failed") from None
        finally:
            os.close(directory)

    @contextmanager
    def import_lock(self) -> Iterator[bool]:
        with self._master():
            lease = AdvisoryLock(self._root / "artifacts" / ".import.lock").try_acquire()
            try:
                yield lease is not None
            finally:
                if lease is not None:
                    lease.release()

    def write_reserved_artifact(self, artifact: PendingArtifact, raw_bytes: bytes) -> None:
        name = _artifact_name(artifact.rel_path, artifact.artifact_id)
        if (
            not raw_bytes
            or len(raw_bytes) != artifact.byte_size
            or hashlib.sha256(raw_bytes).hexdigest() != artifact.sha256
        ):
            raise PersistenceError("artifact:reservation_mismatch")
        temp = name + ".tmp"
        with self._master() as directory:
            if _file_stat(directory, name) is not None:
                raise PersistenceError("artifact:already_exists")
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
            descriptor = os.open(temp, flags, 0o600, dir_fd=directory)
            try:
                with os.fdopen(descriptor, "wb") as output:
                    output.write(raw_bytes)
                    output.flush()
                    os.fsync(output.fileno())
                os.replace(temp, name, src_dir_fd=directory, dst_dir_fd=directory)
                os.fsync(directory)
            finally:
                if _file_stat(directory, temp) is not None:
                    os.unlink(temp, dir_fd=directory)

    def delete_staged_or_orphan(self, artifact_id: str, rel_path: str) -> None:
        name = _artifact_name(rel_path, artifact_id)
        with self._master() as directory:
            if _file_stat(directory, name) is not None:
                os.unlink(name, dir_fd=directory)
                os.fsync(directory)

    def cleanup_orphan_files(self, *, is_referenced: Callable[[str, str], bool], now: datetime) -> int:
        """Delete old files, half-written ones too, that no artifact row names."""
        removed = 0
        with self._master() as directory:
            for name in os.listdir(directory):
                match = _FILENAME.fullmatch(name.removesuffix(".tmp"))
                info = None if match is None else _file_stat(directory, name)
                if (
                    match is not None
                    and info is not None
                    and now.timestamp() - info.st_mtime > self._grace_seconds
                    and not is_referenced(match["id"], f"{_MASTER}/{name}")
                ):
                    os.unlink(name, dir_fd=directory)
                    removed += 1
        return removed
