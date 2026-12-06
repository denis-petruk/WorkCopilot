"""Local résumé bytes and a single persistent lock for import and cleanup."""

from __future__ import annotations

import fcntl
import hashlib
import os
import re
import stat
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from datetime import datetime
from pathlib import Path

from job_automation.candidate.intake_contracts import PendingArtifact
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


def _dir_identity(path: Path) -> tuple[int, int]:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise PathTraversalError("artifact:unsafe_directory")
    return info.st_dev, info.st_ino


class LocalFileArtifactStore:
    def __init__(self, app_data_root: Path, *, grace_seconds: int = 3600) -> None:
        self._root = app_data_root.absolute()
        if not self._root.is_absolute() or ".." in self._root.parts:
            raise PathTraversalError("artifact:unsafe_directory")
        self._grace_seconds = grace_seconds
        for directory in (self._root, self._root / "artifacts", self._root / _MASTER):
            private_directory(directory)
        self._root_id = _dir_identity(self._root)
        self._artifacts_id = _dir_identity(self._root / "artifacts")
        self._master_id = _dir_identity(self._root / _MASTER)

    @contextmanager
    def _directory(self, *, master: bool) -> Iterator[int]:
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        with ExitStack() as descriptors:
            try:
                directory = os.open("/", flags)
                descriptors.callback(os.close, directory)
                for component in self._root.parts[1:]:
                    directory = os.open(component, flags, dir_fd=directory)
                    descriptors.callback(os.close, directory)
                root_info = os.fstat(directory)
                if (
                    not stat.S_ISDIR(root_info.st_mode)
                    or root_info.st_uid != os.getuid()
                    or root_info.st_mode & 0o022
                    or (root_info.st_dev, root_info.st_ino) != self._root_id
                ):
                    raise PathTraversalError("artifact:unsafe_directory")
                steps = (("artifacts", self._artifacts_id), ("master", self._master_id)) if master else (
                    ("artifacts", self._artifacts_id),
                )
                for component, expected_id in steps:
                    directory = os.open(component, flags, dir_fd=directory)
                    descriptors.callback(os.close, directory)
                    info = os.fstat(directory)
                    if (
                        not stat.S_ISDIR(info.st_mode)
                        or info.st_uid != os.getuid()
                        or info.st_mode & 0o022
                        or (info.st_dev, info.st_ino) != expected_id
                    ):
                        raise PathTraversalError("artifact:unsafe_directory")
            except OSError:
                raise PathTraversalError("artifact:unsafe_directory") from None
            try:
                yield directory
            except OSError:
                raise PersistenceError("artifact:filesystem_operation_failed") from None

    @contextmanager
    def import_lock(self) -> Iterator[bool]:
        with self._directory(master=False) as directory:
            try:
                descriptor = os.open(
                    ".import.lock",
                    os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                    0o600,
                    dir_fd=directory,
                )
            except OSError:
                raise PathTraversalError("artifact:unsafe_import_lock") from None
            try:
                fd_info = os.fstat(descriptor)
                require_private_file(fd_info)
                try:
                    path_info = os.stat(".import.lock", dir_fd=directory, follow_symlinks=False)
                except OSError:
                    raise PathTraversalError("artifact:unsafe_import_lock") from None
                if (fd_info.st_dev, fd_info.st_ino) != (path_info.st_dev, path_info.st_ino):
                    raise PathTraversalError("artifact:unsafe_import_lock")
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    yield False
                else:
                    yield True
            finally:
                # Closing releases the lock. Retain the inode for later callers.
                os.close(descriptor)

    def resolve_path(self, rel_path: str) -> Path:
        name = _artifact_name(rel_path)
        with self._directory(master=True) as directory:
            _file_stat(directory, name)
        return self._root / _MASTER / name

    def write_reserved_artifact(self, artifact: PendingArtifact, raw_bytes: bytes) -> None:
        name = _artifact_name(artifact.rel_path, artifact.artifact_id)
        if (
            not raw_bytes
            or len(raw_bytes) != artifact.byte_size
            or hashlib.sha256(raw_bytes).hexdigest() != artifact.sha256
        ):
            raise PersistenceError("artifact:reservation_mismatch")
        temp = name + ".tmp"
        with self._directory(master=True) as directory:
            if _file_stat(directory, name) is not None:
                raise PersistenceError("artifact:already_exists")
            descriptor = os.open(
                temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory
            )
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
        with self._directory(master=True) as directory:
            if _file_stat(directory, name) is not None:
                os.unlink(name, dir_fd=directory)
                os.fsync(directory)

    def cleanup_orphan_files(self, *, is_referenced: Callable[[str, str], bool], now: datetime) -> int:
        removed = 0
        with self._directory(master=True) as directory:
            for name in os.listdir(directory):
                match = _FILENAME.fullmatch(name.removesuffix(".tmp"))
                if match is None:
                    continue
                info = _file_stat(directory, name)
                if (
                    info is not None
                    and now.timestamp() - info.st_mtime > self._grace_seconds
                    and not is_referenced(match["id"], f"{_MASTER}/{name}")
                ):
                    os.unlink(name, dir_fd=directory)
                    removed += 1
            if removed:
                os.fsync(directory)
        return removed
