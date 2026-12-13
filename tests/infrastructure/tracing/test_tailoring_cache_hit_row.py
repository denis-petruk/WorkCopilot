"""S31-08: a cache-hit tailoring writes a trace row (no personal data); writer_raw.json is kept, not rebuilt (F47)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, cast

import pytest

from job_automation.infrastructure.tracing.trace_sink import JsonlTraceSink, read_recent_traces
from job_automation.orchestration import run_graph
from job_automation.tailoring.application.files import writer_raw_files


class _Service:
    def __init__(self, raw: Any) -> None:
        self._raw = raw

    async def gated(self, job: Any) -> Any:
        return SimpleNamespace(
            pair=None, resume_flags=(), letter_flags=(), outcome="passed", gate_calls=0, raw=self._raw
        )


def _tailor(service: Any, sink: Any) -> Any:
    return run_graph.gated_tailor(
        service, render_resume=lambda t: b"r", render_letter=lambda *a, **k: b"l", trace=sink.record_direct
    )


def test_cache_hit_writes_trace_row(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(run_graph, "document_files", lambda *a, **k: {})
    sink = JsonlTraceSink(tmp_path)
    job = SimpleNamespace(job_id="job-secret-title", title="Secret Title", company="Secret Corp")
    asyncio.run(_tailor(_Service(None), sink)(job))
    rows = [r for r in read_recent_traces(tmp_path) if r.get("event") == "tailor.cache_hit"]
    assert len(rows) == 1
    row = rows[0]
    assert isinstance(row.get("trace_id"), str) and row["trace_id"]
    assert str(row.get("ts")).endswith("Z")
    assert row.get("trace_meta") == {"node": "tailor"}
    assert "Secret" not in repr(row)


def test_fresh_draft_writes_no_cache_hit_row_and_keeps_writer_raw(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run_graph, "document_files", lambda *a, **k: {})
    sink = JsonlTraceSink(tmp_path)
    raw = SimpleNamespace(draft={"k": 1}, revision=None, bullet_drops=())
    posting = asyncio.run(_tailor(_Service(raw), sink)(SimpleNamespace()))
    assert "writer_raw.json" in posting.files
    assert posting.files["writer_raw.json"] == writer_raw_files(cast(Any, raw))["writer_raw.json"]
    assert [r for r in read_recent_traces(tmp_path) if r.get("event") == "tailor.cache_hit"] == []
