"""Private JSONL files under ``<app_data_root>/traces/``."""

from __future__ import annotations

import json
import os
import threading
from datetime import UTC, datetime
from pathlib import Path

from job_automation.infrastructure.storage.sqlite import private_directory, require_private_file
from job_automation.shared.errors import PersistenceError
from job_automation.shared.llm_trace import run_trace_fields


class JsonlTraceSink:
    """Thread-safe, user-only sink: one line per record, one file per day."""

    def __init__(self, app_data_root: Path) -> None:
        self._dir = app_data_root / "traces"
        self._lock = threading.Lock()

    def __call__(self, record: dict[str, object]) -> None:
        """A trace never fails the work it describes, and is never written through a symlink."""
        now = datetime.now(UTC)
        row = {"ts": now.strftime("%Y-%m-%dT%H:%M:%S.%fZ"), **record, **run_trace_fields()}
        line = (json.dumps(row, ensure_ascii=False, default=str) + "\n").encode("utf-8")
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK
        try:
            private_directory(self._dir)
            with self._lock:
                fd = os.open(self._dir / f"{now:%Y-%m-%d}.jsonl", flags, 0o600)
                try:
                    require_private_file(os.fstat(fd))
                    os.write(fd, line)
                finally:
                    os.close(fd)
        except (OSError, PersistenceError):
            pass
