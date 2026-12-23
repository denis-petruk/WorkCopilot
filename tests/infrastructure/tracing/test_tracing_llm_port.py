"""The trace file is private and one JSON object per line."""

from __future__ import annotations

from pathlib import Path

from job_automation.infrastructure.tracing.trace_sink import build_trace_sink
from job_automation.shared.llm_trace import run_trace
from tests.support.traces import read_recent_traces


def test_rows_are_appended_to_a_private_file_with_the_run_ids(tmp_path: Path) -> None:
    root = tmp_path / "data"
    sink = build_trace_sink(root)
    sink({"event": "call.completed"})
    with run_trace("extract", "run-1", {}):
        sink.record_direct({"event": "call.failed"})

    (path,) = (root / "traces").iterdir()
    assert path.stat().st_mode & 0o777 == 0o600 and path.parent.stat().st_mode & 0o777 == 0o700
    second, first = read_recent_traces(root)
    assert first["event"] == "call.completed" and first["ts"] and "run_id" not in first
    assert (second["event"], second["node"], second["run_id"]) == ("call.failed", "extract", "run-1")


def test_a_linked_trace_file_is_not_written_through(tmp_path: Path) -> None:
    root = tmp_path / "data"
    sink = build_trace_sink(root)
    sink({"event": "one"})
    (path,) = (root / "traces").iterdir()
    target = tmp_path / "elsewhere"
    target.write_text("")
    path.unlink()
    path.symlink_to(target)
    sink({"event": "two"})  # a trace never fails the work it describes
    assert target.read_text() == ""
