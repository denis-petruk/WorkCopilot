"""Private JSONL files under ``<app_data_root>/traces/``."""

from __future__ import annotations

import json
import os
import threading
from datetime import UTC, datetime
from pathlib import Path

from job_automation.infrastructure.storage.sqlite import private_directory, require_private_file
from job_automation.shared.errors import PersistenceError
from job_automation.shared.llm_trace import TracePublisher, TracingLLMPort, run_trace_fields


def append_private(
    directory: Path,
    name: str,
    data: bytes,
    lock: threading.Lock,
    *,
    required: bool = False,
    header: bytes = b"",
) -> None:
    """Append to a private regular file without following symlinks; failures propagate only when ``required``.

    ``header`` is written first, through the same descriptor, when the file is empty.
    """
    try:
        private_directory(directory)
        with lock:
            flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK
            fd = os.open(directory / name, flags, 0o600)
            try:
                info = os.fstat(fd)
                require_private_file(info)
                payload = (header if info.st_size == 0 else b"") + data
                if os.write(fd, payload) != len(payload):
                    raise OSError("incomplete private record")
            finally:
                os.close(fd)
    except (OSError, PersistenceError):
        if required:
            raise


class JsonlTraceSink:
    """Thread-safe, user-only sink: one line per record, one file per day."""

    def __init__(self, app_data_root: Path) -> None:
        self._dir = app_data_root / "traces"
        self._lock = threading.Lock()

    def __call__(self, record: dict[str, object]) -> None:
        now = datetime.now(UTC)
        row = {"ts": now.strftime("%Y-%m-%dT%H:%M:%S.%fZ"), **record, **run_trace_fields()}
        line = (json.dumps(row, ensure_ascii=False, default=str) + "\n").encode("utf-8")
        append_private(self._dir, f"{now:%Y-%m-%d}.jsonl", line, self._lock)

    record_direct = __call__


def build_trace_sink(app_data_root: Path) -> JsonlTraceSink:
    return JsonlTraceSink(app_data_root)


def build_trace_publisher(app_data_root: Path) -> TracePublisher:
    return TracePublisher(JsonlTraceSink(app_data_root))


__all__ = ["JsonlTraceSink", "TracingLLMPort", "append_private", "build_trace_publisher", "build_trace_sink"]
