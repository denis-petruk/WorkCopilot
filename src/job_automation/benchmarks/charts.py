"""Benchmark charts: one general renderer from ``benchmarks/<suite>/results.json`` to per-suite and overview SVGs."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from html import escape
from pathlib import Path
from typing import Any, Final

import pandas as pd

BenchmarkRow = tuple[str, str, float, float, str, float, bool]


def _parse_det_share(raw: str) -> float:
    text = raw.strip().lower()
    if text in {"", "n/a", "na", "none"}:
        return float("nan")
    value = float(text)
    if not 0.0 <= value <= 1.0:
        raise ValueError(f"deterministic share must be within [0, 1], got {value}")
    return value


def build_metrics_frame(rows: Sequence[BenchmarkRow]) -> pd.DataFrame:
    """Validate benchmark rows and return a normalized :class:`pandas.DataFrame`."""
    if not rows:
        raise ValueError("build_metrics_frame requires at least one benchmark row")
    records: list[dict[str, object]] = []
    for stage, prompt_version, accuracy, calls_per_item, det_share_raw, p50_ms, passed in rows:
        if not 0.0 <= accuracy <= 1.0:
            raise ValueError(f"accuracy for stage {stage!r} must be within [0, 1], got {accuracy}")
        if calls_per_item < 0.0:
            raise ValueError(f"calls_per_item for stage {stage!r} must be >= 0, got {calls_per_item}")
        if p50_ms < 0.0:
            raise ValueError(f"p50_ms for stage {stage!r} must be >= 0, got {p50_ms}")
        records.append(
            {
                "stage": stage,
                "prompt_version": prompt_version,
                "accuracy": float(accuracy),
                "calls_per_item": float(calls_per_item),
                "det_share": _parse_det_share(det_share_raw),
                "p50_ms": float(p50_ms),
                "passed": bool(passed),
            }
        )
    return pd.DataFrame(
        records,
        columns=["stage", "prompt_version", "accuracy", "calls_per_item", "det_share", "p50_ms", "passed"],
    )


def export_metrics_csv(rows: Sequence[BenchmarkRow], output_dir: Path) -> Path:
    """Write the validated summary rows to ``metrics_latest.csv`` and return its path."""
    frame = build_metrics_frame(rows)
    output_dir.mkdir(parents=True, exist_ok=True)
    csv_path = output_dir / "metrics_latest.csv"
    frame.to_csv(csv_path, index=False)
    return csv_path


SUITE_TITLES: dict[str, str] = {
    "02-match": "02-match: does the matcher keep or skip the right postings",
    "03-tailor": "03-tailor: does the tailored résumé stay true to the candidate's real experience",
    "04-forms": "04-forms: does the form filler put the right answer in the right field",
    "05-resolve": "05-resolve: does a parked posting get resolved and the right gaps get recommended",
    "07-run": "07-run: does each `run` end with the right outcome per posting",
    "11-pipeline": "11-pipeline: does one posting go from search to tailored PDF with the right result",
    "16-extraction": "16-extraction: does the model read requirements and résumé skills out of the text",
}
_FONT = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif"
_STYLE = (
    f"<style>text {{ font-family: {_FONT}; fill: #0f172a; }} .t {{ font-size: 18px; font-weight: 700; }} "
    ".s {{ font-size: 12px; fill: #475569; }} .h {{ font-size: 13px; font-weight: 700; }} "
    ".m {{ font-size: 11px; fill: #475569; }} .v {{ font-size: 11.5px; font-weight: 600; }} "
    ".b {{ font-size: 11px; font-weight: 700; fill: #ffffff; }}</style>"
).replace("{{", "{").replace("}}", "}")
_COLORS = {
    "pass": "#16a34a", "fail": "#dc2626", "acc": "#2563eb", "det": "#0d9488", "cost": "#d97706", "track": "#e2e8f0",
    "threshold": "#334155",
}
_WIDTH, _LABEL_W, _BAR_X, _BAR_W = 920, 250, 270, 380
# Suite SVGs: wider label column (metric labels up to ~300px at 13px bold) and canvas so right-hand value text fits.
_SUITE_WIDTH, _SUITE_BAR_X, _SUITE_BAR_W = 1010, 330, 380
_MAX_CASE_ROWS = 40
TRENDS_MAX_REVISIONS: Final[int] = 30
TRENDS_PANELS: Final[tuple[str, ...]] = ("accuracy", "calls", "det share")  # panel titles
_TRENDS_COLUMNS: Final[Mapping[str, str]] = {
    "accuracy": "accuracy",
    "calls": "calls_per_item",
    "det share": "det_share",
}  # panel title -> history.csv column
_TRENDS_PALETTE: Final[tuple[str, ...]] = ("#2563eb", "#0d9488", "#d97706", "#dc2626", "#7c3aed", "#16a34a")
_TRENDS_PANEL_H = 150
_TRENDS_LEFT, _TRENDS_PLOT_W, _TRENDS_PLOT_H = 90.0, 780.0, 90.0


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.1f}%"


def _num(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.4g}"


def _short(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _frame(height: int, body: list[str], width: int = _WIDTH) -> str:
    head = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">'
    )
    box = f'<rect width="{width}" height="{height}" rx="12" fill="#ffffff" stroke="#cbd5e1"/>'
    return "\n".join([head, _STYLE, box, *body, "</svg>"]) + "\n"


def _bar(x: float, y: float, w: float, h: float, share: float | None, colour: str) -> list[str]:
    out = [f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="3" fill="{_COLORS["track"]}"/>']
    if share:
        fill = max(2.0, w * share)
        out.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{fill:.1f}" height="{h:.1f}" rx="3" fill="{colour}"/>')
    return out


def _threshold(x: float, y: float, h: float, share: float | None) -> list[str]:
    if share is None:
        return []
    tx = x + _BAR_W * share
    return [
        f'<line x1="{tx:.1f}" y1="{y - 3:.1f}" x2="{tx:.1f}" y2="{y + h + 3:.1f}" stroke="{_COLORS["threshold"]}" '
        'stroke-width="2" stroke-dasharray="4,2"/>'
    ]


def _text(x: float, y: float, cls: str, text: str) -> str:
    return f'<text x="{x:.0f}" y="{y:.0f}" class="{cls}">{escape(text)}</text>'


def _legend(y: float, items: Sequence[tuple[str, str]]) -> list[str]:
    out: list[str] = []
    x = 28.0
    for colour, label in items:
        out.append(f'<rect x="{x:.0f}" y="{y - 10:.0f}" width="12" height="12" rx="3" fill="{colour}"/>')
        out.append(f'<text x="{x + 17:.0f}" y="{y:.0f}" class="m">{escape(label)}</text>')
        x += 24 + 6.2 * len(label)
    return out


def _totals(doc: dict[str, Any]) -> dict[str, Any]:
    totals: dict[str, Any] = doc["totals"]
    return totals


def _suite_svg(doc: dict[str, Any], runs: Sequence[dict[str, Any]]) -> str:
    suite, totals = str(doc["suite"]), _totals(doc)
    cases = sorted(doc["cases"], key=lambda c: bool(c["passed"]))  # failures first, stable
    shown = cases[:_MAX_CASE_ROWS]
    threshold = totals.get("accuracy_threshold")
    acc, det = totals.get("accuracy"), totals.get("determinism_share")
    title = SUITE_TITLES.get(suite, suite)
    body = [
        f'<text x="28" y="34" class="t">{escape(title)}</text>',
        _text(28, 54, "s", f"prompt {doc['prompt_version']} · scorer {doc['scorer_version']} · {doc['split']} split"
              f" · {doc['model']} · generated {doc['generated_at']}"),
    ]
    right = _SUITE_BAR_X + _SUITE_BAR_W + 12
    y = 84.0
    label = f'Accuracy ({escape(str(totals.get("accuracy_metric", "accuracy")))})'
    body.append(f'<text x="28" y="{y + 12:.0f}" class="h">{label}</text>')
    body += _bar(_SUITE_BAR_X, y, _SUITE_BAR_W, 16, acc, _COLORS["acc"]) + _threshold(_SUITE_BAR_X, y, 16, threshold)
    note = "no accuracy bar in the gate" if threshold is None else f"pass threshold {_pct(threshold)}"
    body.append(f'<text x="{right}" y="{y + 12:.0f}" class="v">{_pct(acc)} ({escape(note)})</text>')
    y += 30
    body.append(f'<text x="28" y="{y + 12:.0f}" class="h">Determinism (no model call)</text>')
    body += _bar(_SUITE_BAR_X, y, _SUITE_BAR_W, 16, det, _COLORS["det"])
    body.append(f'<text x="{right}" y="{y + 12:.0f}" class="v">{_pct(det)}</text>')
    y += 30
    calls = totals.get("calls_per_item")
    body.append(f'<text x="28" y="{y + 12:.0f}" class="h">Model calls per item (lower is cheaper)</text>')
    cost = None if calls is None else min(1.0, calls / max(3.0, calls))
    body += _bar(_SUITE_BAR_X, y, _SUITE_BAR_W, 16, cost, _COLORS["cost"])
    body.append(f'<text x="{right}" y="{y + 12:.0f}" class="v">{_num(calls)} calls/item</text>')
    y += 30
    body.append(f'<text x="28" y="{y + 12:.0f}" class="h">Median latency (p50)</text>')
    body.append(f'<text x="{_SUITE_BAR_X}" y="{y + 12:.0f}" class="v">{_num(totals.get("p50_ms"))} ms</text>')
    y += 36
    body.append(f'<text x="28" y="{y:.0f}" class="h">Per-case result ({len(cases)} cases; failures first)</text>')
    y += 10
    for case in shown:
        ok = bool(case["passed"])
        score = float(case["score"]) if case.get("score") is not None else (1.0 if ok else 0.0)
        colour = _COLORS["pass" if ok else "fail"]
        body.append(f'<text x="28" y="{y + 12:.0f}" class="m">{escape(_short(str(case["case_id"]), 38))}</text>')
        body += _bar(_SUITE_BAR_X, y, _SUITE_BAR_W, 14, score if ok else max(score, 0.04), colour)
        detail = f"{'PASS' if ok else 'FAIL'} · {case.get('calls', 0)} calls"
        if case.get("latency_ms") is not None:
            detail += f" · {case['latency_ms']:.3g} ms"
        if case.get("reason"):
            detail += f" · {_short(str(case['reason']), 30)}"
        body.append(f'<text x="{right}" y="{y + 11:.0f}" class="m">{escape(detail)}</text>')
        y += 19
    if len(cases) > len(shown):
        body.append(_text(28, y + 12, "m", f"+ {len(cases) - len(shown)} more passing cases not drawn"))
        y += 19
    if len(runs) >= 2:
        y += 14
        body.append(f'<text x="28" y="{y:.0f}" class="h">Change between runs (accuracy, calls/item, p50)</text>')
        y += 10
        previous: float | None = None
        for run in runs:
            t = _totals(run)
            run_acc = t.get("accuracy")
            delta = "" if previous is None or run_acc is None else f" ({(run_acc - previous) * 100:+.1f} pts)"
            previous = run_acc if run_acc is not None else previous
            body.append(_text(28, y + 12, "m", _short(str(run["prompt_version"]), 38)))
            body += _bar(_SUITE_BAR_X, y, _SUITE_BAR_W, 14, run_acc, _COLORS["acc"])
            text = f"{_pct(run_acc)}{delta} · {_num(t.get('calls_per_item'))} calls · {_num(t.get('p50_ms'))} ms"
            body.append(f'<text x="{right}" y="{y + 11:.0f}" class="m">{escape(text)}</text>')
            y += 19
    y += 22
    body += _legend(y, [
        (_COLORS["acc"], "accuracy"), (_COLORS["det"], "determinism"), (_COLORS["cost"], "calls/item"),
        (_COLORS["pass"], "case passed"), (_COLORS["fail"], "case failed"),
        (_COLORS["threshold"], "pass threshold (dashed)"),
    ])
    return _frame(int(y + 22), body, _SUITE_WIDTH)


def _overview_svg(docs: Sequence[dict[str, Any]]) -> str:
    body = [
        '<text x="28" y="34" class="t">All benchmark suites at a glance</text>',
        _text(28, 54, "s", "Held-out split. Bars: accuracy and determinism (0-100%); dashed line: accuracy threshold."),
        '<text x="270" y="82" class="h">Accuracy / determinism</text>',
        '<text x="690" y="82" class="h">Calls/item · p50 ms</text>',
    ]
    y = 96.0
    for doc in docs:
        t = _totals(doc)
        body.append(f'<text x="28" y="{y + 15:.0f}" class="h">{escape(str(doc["suite"]))}</text>')
        body += _bar(_BAR_X, y, _BAR_W, 14, t.get("accuracy"), _COLORS["acc"])
        body += _threshold(_BAR_X, y, 14, t.get("accuracy_threshold"))
        body += _bar(_BAR_X, y + 18, _BAR_W, 10, t.get("determinism_share"), _COLORS["det"])
        body.append(f'<text x="{_BAR_X + _BAR_W + 8}" y="{y + 12:.0f}" class="v">{_pct(t.get("accuracy"))}</text>')
        body.append(_text(_BAR_X + _BAR_W + 8, y + 27, "m", f"det {_pct(t.get('determinism_share'))}"))
        body.append(f'<text x="750" y="{y + 12:.0f}" class="v">{_num(t.get("calls_per_item"))} calls</text>')
        body.append(f'<text x="750" y="{y + 27:.0f}" class="m">{_num(t.get("p50_ms"))} ms</text>')
        ok = bool(t.get("gate_passed", all(c["passed"] for c in doc["cases"])))
        colour = _COLORS["pass" if ok else "fail"]
        body.append(f'<rect x="840" y="{y + 4:.0f}" width="54" height="20" rx="10" fill="{colour}"/>')
        body.append(f'<text x="867" y="{y + 18:.0f}" text-anchor="middle" class="b">{"PASS" if ok else "FAIL"}</text>')
        y += 46
    body += _legend(y + 8, [
        (_COLORS["acc"], "accuracy"), (_COLORS["det"], "determinism (0 model calls)"),
        (_COLORS["threshold"], "accuracy pass threshold (dashed)"), (_COLORS["fail"], "gate FAIL"),
        (_COLORS["pass"], "gate PASS"),
    ])
    return _frame(int(y + 40), body)


def _load(path: Path) -> dict[str, Any] | None:
    doc = json.loads(path.read_text(encoding="utf-8"))
    return doc if isinstance(doc, dict) and "totals" in doc and "cases" in doc and "suite" in doc else None


def render_result_charts(benchmarks_dir: Path, runs: Sequence[Path] = ()) -> list[Path]:
    """Render ``charts/<suite>.svg`` and ``charts/overview.svg`` from each ``<suite>/results.json`` (no suite is run).

    ``runs`` are extra saved result files (``--save-dir`` output); two or more runs of a suite add a comparison.
    """
    docs = [d for p in sorted(benchmarks_dir.glob("*/results.json")) if (d := _load(p)) is not None]
    extra = [d for p in runs if (d := _load(p)) is not None]
    out = benchmarks_dir / "charts"
    out.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for doc in docs:
        suite_runs = [doc, *(e for e in extra if e["suite"] == doc["suite"])]
        path = out / f"{doc['suite']}.svg"
        path.write_text(_suite_svg(doc, suite_runs), encoding="utf-8")
        written.append(path)
    if docs:
        overview = out / "overview.svg"
        overview.write_text(_overview_svg(docs), encoding="utf-8")
        written.append(overview)
    return written


Revision = tuple[str, str, str]


def _finite(raw: object) -> float | None:
    try:
        value = float(str(raw).strip())
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _trends_frame(
    rows: Sequence[Mapping[str, str]],
) -> tuple[list[Revision], dict[str, dict[int, dict[str, float]]]]:
    """Return the last ``TRENDS_MAX_REVISIONS`` distinct revisions (first-seen order) and per-suite numeric points."""
    keys: list[Revision] = []
    seen: set[Revision] = set()
    cells: dict[Revision, dict[str, dict[str, float]]] = {}
    for row in rows:
        key: Revision = (str(row.get("date") or ""), str(row.get("ticket") or ""), str(row.get("commit") or ""))
        if key not in seen:
            seen.add(key)
            keys.append(key)
        suite = str(row.get("suite") or "").strip()
        if not suite:
            continue
        metrics = {
            name: value for name in TRENDS_PANELS if (value := _finite(row.get(_TRENDS_COLUMNS[name]))) is not None
        }
        cells.setdefault(key, {}).setdefault(suite, {}).update(metrics)
    keys = keys[-TRENDS_MAX_REVISIONS:]
    index = {key: i for i, key in enumerate(keys)}
    series: dict[str, dict[int, dict[str, float]]] = {}
    for key in keys:
        for suite, metrics in cells.get(key, {}).items():
            series.setdefault(suite, {})[index[key]] = metrics
    return keys, series


def _ordered_suites(series: Mapping[str, object]) -> list[str]:
    known = [suite for suite in SUITE_TITLES if suite in series]
    return known + sorted(suite for suite in series if suite not in SUITE_TITLES)


def _trends_panel_svg(
    keys: Sequence[Revision],
    series: Mapping[str, dict[int, dict[str, float]]],
    suites: Sequence[str],
    panel: str,
    top: float,
) -> list[str]:
    n = len(keys)
    values = [v[panel] for points in series.values() for v in points.values() if panel in v]
    ymax = 1.0 if panel != "calls" else max(1.0, max(values, default=1.0))
    plot_y = top + 24

    def x_at(i: int) -> float:
        return _TRENDS_LEFT + (_TRENDS_PLOT_W * i / (n - 1) if n > 1 else _TRENDS_PLOT_W / 2)

    def y_at(value: float) -> float:
        return plot_y + _TRENDS_PLOT_H - _TRENDS_PLOT_H * value / ymax

    out = [
        _text(28, top + 14, "h", panel),
        _text(28, plot_y + _TRENDS_PLOT_H, "m", "0"),
        _text(28, plot_y + 4, "m", f"{ymax:.2f}"),
    ]
    for i, key in enumerate(keys):
        out.append(
            f'<text x="{x_at(i):.1f}" y="{plot_y + _TRENDS_PLOT_H + 14:.1f}" text-anchor="middle" class="m">'
            f"{escape(key[1] or key[2])}</text>"
        )
    for s, suite in enumerate(suites):
        colour = _TRENDS_PALETTE[s % len(_TRENDS_PALETTE)]
        pts = [(x_at(i), y_at(v[panel])) for i, v in sorted(series.get(suite, {}).items()) if panel in v]
        if len(pts) >= 2:
            coords = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
            out.append(f'<polyline points="{coords}" fill="none" stroke="{colour}" stroke-width="2"/>')
        out += [f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.5" fill="{colour}"/>' for x, y in pts]
    return out


def _trends_placeholder_svg() -> str:
    body = [
        '<text x="28" y="34" class="t">Benchmark trends across revisions</text>',
        _text(28, 60, "s", "no history yet: benchmarks/history.csv has no rows to plot"),
    ]
    return _frame(100, body)


def _trends_svg(rows: Sequence[Mapping[str, str]]) -> str:
    keys, series = _trends_frame(rows)
    if not keys:
        return _trends_placeholder_svg()
    suites = _ordered_suites(series)
    body = [
        '<text x="28" y="34" class="t">Benchmark trends across revisions</text>',
        _text(28, 54, "s", f"{len(keys)} of last {TRENDS_MAX_REVISIONS} revisions; x-axis = ticket"),
    ]
    for p, panel in enumerate(TRENDS_PANELS):
        body += _trends_panel_svg(keys, series, suites, panel, 84.0 + p * _TRENDS_PANEL_H)
    legend_y = 84.0 + len(TRENDS_PANELS) * _TRENDS_PANEL_H + 10
    body += _legend(legend_y, [(_TRENDS_PALETTE[s % len(_TRENDS_PALETTE)], suite) for s, suite in enumerate(suites)])
    return _frame(int(legend_y + 30), body)


def render_trends_chart(rows: Sequence[Mapping[str, str]], out_path: Path) -> Path:
    """Write a deterministic ``trends.svg`` from ``history.csv`` rows (placeholder when there are none)."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(_trends_svg(rows), encoding="utf-8")
    return out_path
