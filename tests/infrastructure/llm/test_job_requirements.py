"""Offline verification of the retired stage-10 extraction path."""

from __future__ import annotations

import re
from pathlib import Path


def test_no_repair_symbols_remain() -> None:  # SCE-03
    src = Path(__file__).resolve().parents[2] / "src"
    pattern = re.compile(r"LLMJobRequirementsExtractor|repaired")
    hits = [p.name for p in src.rglob("*.py") if pattern.search(p.read_text("utf-8"))]
    assert hits == []
