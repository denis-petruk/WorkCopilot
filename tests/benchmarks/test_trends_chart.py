"""Tests for the deterministic trends SVG renderer (S23-01)."""

from __future__ import annotations

import csv
import io
from pathlib import Path
from xml.etree import ElementTree

from job_automation.benchmarks.charts import TRENDS_MAX_REVISIONS, TRENDS_PANELS, render_trends_chart
from job_automation.benchmarks.runner import HISTORY_COLUMNS

_HEADER = ",".join(HISTORY_COLUMNS)


def _rows(text: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(text)))


def _three_revision_history() -> list[dict[str, str]]:
    return _rows(
        "\n".join(
            [
                _HEADER,
                "2026-01-01,T1,aaa1111,02-match,v1,0.80,1.10,0.08,1.0,True",
                "2026-01-01,T1,aaa1111,07-run,v1,1.00,2.80,0.09,1.0,True",
                "2026-01-02,T2,bbb2222,02-match,v1,0.82,1.05,0.08,1.0,True",
                "2026-01-02,T2,bbb2222,07-run,v1,1.00,2.70,0.09,1.0,True",
                "2026-01-03,T3,ccc3333,02-match,v1,0.85,1.00,0.10,1.0,True",
                "2026-01-03,T3,ccc3333,07-run,v1,1.00,2.60,0.11,1.0,True",
            ]
        )
    )


def _parse(path: Path) -> ElementTree.Element:
    return ElementTree.fromstring(path.read_bytes())


def test_trends_chart_same_history_identical_bytes(tmp_path: Path) -> None:
    rows = _three_revision_history()
    first = render_trends_chart(rows, tmp_path / "a" / "trends.svg")
    second = render_trends_chart(rows, tmp_path / "b" / "trends.svg")
    assert first.read_bytes() == second.read_bytes()
    root = _parse(first)
    assert root.tag.endswith("svg")
    text = first.read_text(encoding="utf-8")
    assert "02-match" in text
    assert "07-run" in text
    for panel in TRENDS_PANELS:
        assert panel in text
    # every panel draws points: 2 suites x 3 revisions x 3 panels
    assert text.count("<circle") == 18
    assert text.count("<polyline") == 6


def test_trends_chart_single_row_history(tmp_path: Path) -> None:
    rows = _rows("\n".join([_HEADER, "2026-01-01,T1,aaa1111,02-match,v1,0.80,1.10,0.08,1.0,True"]))
    path = render_trends_chart(rows, tmp_path / "trends.svg")
    root = _parse(path)
    assert root.tag.endswith("svg")
    text = path.read_text(encoding="utf-8")
    assert "<polyline" not in text
    assert "<circle" in text or "<rect" in text


def test_trends_chart_non_numeric_cells_skipped(tmp_path: Path) -> None:
    rows = _rows(
        "\n".join(
            [
                _HEADER,
                "2026-01-01,T1,aaa1111,02-match,v1,n/a,1.10,0.08,1.0,True",
                "2026-01-02,T2,bbb2222,02-match,v1,,1.05,0.08,1.0,True",
                "2026-01-03,T3,ccc3333,02-match,v1,0.85,1.00,0.10,1.0,True",
            ]
        )
    )
    path = render_trends_chart(rows, tmp_path / "trends.svg")
    root = _parse(path)
    assert root.tag.endswith("svg")


def test_trends_chart_caps_revisions(tmp_path: Path) -> None:
    count = TRENDS_MAX_REVISIONS + 10
    lines = [_HEADER]
    for i in range(count):
        lines.append(f"2026-02-{(i % 28) + 1:02d},T{i:02d},c{i:04d},02-match,v1,0.80,1.00,0.10,1.0,True")
    path = render_trends_chart(_rows("\n".join(lines)), tmp_path / "trends.svg")
    text = path.read_text(encoding="utf-8")
    assert "T00" not in text
    assert "T09" not in text
    assert "T10" in text
    assert f"T{count - 1:02d}" in text


def test_trends_chart_empty_rows_placeholder(tmp_path: Path) -> None:
    path = render_trends_chart([], tmp_path / "trends.svg")
    root = _parse(path)
    assert root.tag.endswith("svg")
    assert "no history" in path.read_text(encoding="utf-8")
