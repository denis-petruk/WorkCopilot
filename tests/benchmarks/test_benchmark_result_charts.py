"""Per-suite result JSON, the per-suite/overview SVG charts, and the standalone ``bench charts`` command."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest

from job_automation.benchmarks import charts, runner
from job_automation.entrypoints import app

KEYS = {"suite", "dataset", "scorer_version", "prompt_version", "model", "split", "generated_at", "totals", "cases"}
TOTAL_KEYS = {"accuracy", "accuracy_metric", "accuracy_threshold", "determinism_share", "calls_per_item", "p50_ms"}
CASE_KEYS = {"case_id", "passed", "score", "calls", "latency_ms", "reason"}


def _result(suite: str, *, prompt: str = "p-v1", accuracy: float = 0.9) -> dict[str, Any]:
    cases = [
        {"case_id": f"{suite}-alpha", "passed": True, "score": 1.0, "calls": 1, "latency_ms": 2.5, "reason": ""},
        {"case_id": f"{suite}-beta", "passed": False, "score": 0.0, "calls": 2, "latency_ms": None, "reason": "route"},
    ]
    return {
        "suite": suite, "dataset": f"{suite}-v1", "scorer_version": f"{suite}-v1", "prompt_version": prompt,
        "model": "recorded-fake", "split": "held-out", "generated_at": "2026-12-12",
        "totals": {
            "accuracy": accuracy, "accuracy_metric": "route_accuracy", "accuracy_threshold": 0.85,
            "determinism_share": 0.5, "calls_per_item": 1.5, "p50_ms": 2.5, "gate_passed": True,
        },
        "cases": cases,
    }


def _write(root: Path, suite: str, **kw: Any) -> Path:
    path = root / suite / "results.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(_result(suite, **kw)), encoding="utf-8")
    return path


def test_suite_svg_shows_case_ids_threshold_and_title(tmp_path: Path) -> None:
    _write(tmp_path, "02-match")
    written = charts.render_result_charts(tmp_path)
    svg = (tmp_path / "charts" / "02-match.svg").read_text(encoding="utf-8")
    assert ET.fromstring(svg).tag.endswith("svg")
    assert "02-match-alpha" in svg and "02-match-beta" in svg
    assert "pass threshold 85.0%" in svg
    assert "does the matcher keep or skip the right postings" in svg
    assert tmp_path / "charts" / "02-match.svg" in written


def test_overview_includes_every_suite(tmp_path: Path) -> None:
    for suite in ("02-match", "03-tailor", "04-forms"):
        _write(tmp_path, suite)
    charts.render_result_charts(tmp_path)
    overview = (tmp_path / "charts" / "overview.svg").read_text(encoding="utf-8")
    assert ET.fromstring(overview).tag.endswith("svg")
    assert all(s in overview for s in ("02-match", "03-tailor", "04-forms"))


def test_output_is_byte_identical_for_identical_input(tmp_path: Path) -> None:
    _write(tmp_path, "02-match")
    _write(tmp_path, "03-tailor")
    charts.render_result_charts(tmp_path)
    first = {p.name: p.read_bytes() for p in (tmp_path / "charts").iterdir()}
    charts.render_result_charts(tmp_path)
    assert first == {p.name: p.read_bytes() for p in (tmp_path / "charts").iterdir()}


def test_extra_runs_show_change_between_runs(tmp_path: Path) -> None:
    _write(tmp_path, "02-match", prompt="p-v1", accuracy=0.8)
    other = tmp_path / "elsewhere" / "run.json"
    other.parent.mkdir()
    other.write_text(json.dumps(_result("02-match", prompt="p-v2", accuracy=0.95)), encoding="utf-8")
    charts.render_result_charts(tmp_path, runs=[other])
    svg = (tmp_path / "charts" / "02-match.svg").read_text(encoding="utf-8")
    assert "p-v1" in svg and "p-v2" in svg and "Change between runs" in svg


def test_standalone_charts_command_runs_no_suite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write(tmp_path / "benchmarks", "02-match")
    monkeypatch.setattr(runner, "_ROOT", tmp_path)

    def boom(*_a: Any, **_k: Any) -> None:
        raise AssertionError("a suite was executed")

    monkeypatch.setattr(runner, "_run", boom)
    assert app.main(["bench", "charts"]) == 0
    assert (tmp_path / "benchmarks" / "charts" / "02-match.svg").is_file()
    assert (tmp_path / "benchmarks" / "charts" / "overview.svg").is_file()


def test_update_docs_writes_results_json_with_documented_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner, "_ROOT", tmp_path)
    (tmp_path / "benchmarks").mkdir()
    # Explicit ticket: the default reads the git branch, which is not a stage-* branch on main or a PR merge ref in CI.
    assert app.main(["bench", "07-run", "--update-docs", "--ticket", "stage-99-test"]) == 0
    data = json.loads((tmp_path / "benchmarks" / "07-run" / "results.json").read_text(encoding="utf-8"))
    assert KEYS <= set(data) and TOTAL_KEYS <= set(data["totals"])
    assert data["suite"] == "07-run" and data["split"] == "held-out" and data["cases"]
    assert all(CASE_KEYS <= set(c) for c in data["cases"])
    assert len(data["generated_at"]) == 10
    text = json.dumps(data)
    assert str(tmp_path) not in text and "/Users" not in text
    assert (tmp_path / "benchmarks" / "charts" / "07-run.svg").is_file()
    assert (tmp_path / "benchmarks" / "charts" / "overview.svg").is_file()


_CHAR_PX = 7.5
_SVG = "{http://www.w3.org/2000/svg}"


def _suite_doc(tmp_path: Path, *, threshold: float | None = 0.85) -> ET.Element:
    path = _write(tmp_path, "02-match")
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["totals"]["accuracy_threshold"] = threshold
    path.write_text(json.dumps(doc), encoding="utf-8")
    charts.render_result_charts(tmp_path)
    return ET.fromstring((tmp_path / "charts" / "02-match.svg").read_text(encoding="utf-8"))


def _texts(root: ET.Element) -> list[ET.Element]:
    return [el for el in root.iter(f"{_SVG}text")]


def test_suite_metric_labels_fit_label_column(tmp_path: Path) -> None:
    root = _suite_doc(tmp_path)
    track = [r for r in root.iter(f"{_SVG}rect") if r.get("fill") == "#e2e8f0"]
    column = min(float(r.get("x", "0")) for r in track) - 28
    metric_prefixes = ("Accuracy (", "Determinism", "Model calls per item", "Median latency")
    labels = [t for t in _texts(root) if (t.text or "").startswith(metric_prefixes)]
    assert len(labels) == 4
    for label in labels:
        assert len(label.text or "") * _CHAR_PX <= column, label.text


def test_suite_viewbox_covers_rightmost_text(tmp_path: Path) -> None:
    root = _suite_doc(tmp_path, threshold=None)
    width = float(root.get("viewBox", "0 0 0 0").split()[2])
    assert float(root.get("width", "0")) == width
    right = [t for t in _texts(root) if float(t.get("x", "0")) > 600]
    assert any("no accuracy bar in the gate" in (t.text or "") for t in right)
    for text in right:
        assert float(text.get("x", "0")) + len(text.text or "") * _CHAR_PX <= width, text.text


def test_threshold_line_is_neutral_and_legend_splits_entries(tmp_path: Path) -> None:
    root = _suite_doc(tmp_path)
    lines = [ln for ln in root.iter(f"{_SVG}line") if ln.get("stroke-dasharray")]
    assert lines, "threshold line missing"
    fail = "#dc2626"
    assert all(ln.get("stroke") != fail for ln in lines)
    texts = [t.text or "" for t in _texts(root)]
    assert "case failed" in texts
    assert "pass threshold (dashed)" in texts
    assert not any("/" in t and "dashed" in t for t in texts)
