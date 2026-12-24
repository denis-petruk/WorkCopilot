"""One program at a time per data folder."""

from __future__ import annotations

import fcntl
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from job_automation.infrastructure.storage.sqlite import private_directory, require_private_file
from job_automation.shared.errors import PersistenceError


@contextmanager
def exclusive(path: Path) -> Iterator[bool]:
    """Whether this program now holds the lock file; it is let go at the end of the block."""
    private_directory(path.parent)
    try:
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError:
        raise PersistenceError("lock:unsafe_lock_file") from None
    try:
        require_private_file(os.fstat(descriptor))
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
        else:
            yield True
    finally:
        os.close(descriptor)  # closing releases the lock
