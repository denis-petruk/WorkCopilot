"""Read back the private JSONL traces a test wrote."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def read_recent_traces(app_data_root: Path, *, limit: int = 30) -> list[dict[str, Any]]:
    """Return up to ``limit`` most recent trace records (newest first)."""
    traces_dir = app_data_root / "traces"
    if not traces_dir.is_dir():
        return []
    files = sorted(traces_dir.glob("*.jsonl"), reverse=True)
    collected: list[dict[str, Any]] = []
    for path in files:
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for raw in reversed(lines):
            if not raw.strip():
                continue
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                collected.append(parsed)
                if len(collected) >= limit:
                    return collected
    return collected
