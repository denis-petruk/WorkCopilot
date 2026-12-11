"""Pandas-backed benchmark analytics, CSV export, and SVG chart rendering."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from html import escape
from pathlib import Path

import pandas as pd

BenchmarkRow = tuple[str, str, float, float, str, float, bool]


@dataclass(frozen=True, slots=True)
class BenchmarkChartArtifacts:
    """Paths written by :func:`render_benchmark_charts`."""

    csv_path: Path
    accuracy_chart: Path
    efficiency_chart: Path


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


def _svg_accuracy_and_determinism(frame: pd.DataFrame, *, mode: str, stamp: str) -> str:
    width = 920
    row_h = 58
    top = 132
    bottom = 52
    height = top + len(frame) * row_h + bottom

    passed_count = int(frame["passed"].sum())
    total_count = len(frame)
    mean_acc_pct = float(frame["accuracy"].mean()) * 100.0
    det_series = frame["det_share"].dropna()
    mean_det_text = f"{float(det_series.mean()) * 100.0:.1f}%" if not det_series.empty else "n/a"

    bar_x = 185
    bar_w = 540
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        "<style>",
        "  text { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; }",
        "  .title { font-size: 19px; font-weight: 700; fill: #0f172a; }",
        "  .subtitle { font-size: 12px; fill: #475569; }",
        "  .kpi-label { font-size: 10px; font-weight: 600; fill: #64748b; text-transform: uppercase; }",
        "  .kpi-val { font-size: 16px; font-weight: 700; fill: #0f172a; }",
        "  .stage { font-size: 13px; font-weight: 700; fill: #0f172a; }",
        "  .prompt { font-size: 10.5px; fill: #64748b; }",
        "  .val { font-size: 11.5px; font-weight: 600; fill: #1e293b; }",
        "  .badge-text { font-size: 10.5px; font-weight: 700; fill: #ffffff; }",
        "  .legend { font-size: 11px; fill: #334155; }",
        "</style>",
        f'<rect width="{width}" height="{height}" rx="14" fill="#ffffff" stroke="#e2e8f0" stroke-width="1.5"/>',
        '<text x="28" y="36" class="title">Benchmark Accuracy &amp; Deterministic Share by Stage</text>',
        f'<text x="28" y="55" class="subtitle">Mode: {escape(mode)} · Snapshot: {escape(stamp)} '
        "· Generated via pandas.DataFrame</text>",
        # KPI cards
        '<rect x="28" y="70" width="170" height="44" rx="8" fill="#f8fafc" stroke="#e2e8f0"/>',
        '<text x="40" y="86" class="kpi-label">Gates Passed</text>',
        f'<text x="40" y="106" class="kpi-val">{passed_count}/{total_count}</text>',
        '<rect x="210" y="70" width="185" height="44" rx="8" fill="#f8fafc" stroke="#e2e8f0"/>',
        '<text x="222" y="86" class="kpi-label">Mean Held-Out Accuracy</text>',
        f'<text x="222" y="106" class="kpi-val">{mean_acc_pct:.1f}%</text>',
        '<rect x="407" y="70" width="215" height="44" rx="8" fill="#f8fafc" stroke="#e2e8f0"/>',
        '<text x="419" y="86" class="kpi-label">Mean Deterministic Share</text>',
        f'<text x="419" y="106" class="kpi-val">{mean_det_text}</text>',
        # Legend
        '<rect x="655" y="78" width="12" height="12" rx="3" fill="#2563eb"/>',
        '<text x="673" y="88" class="legend">Held-Out Accuracy (%)</text>',
        '<rect x="655" y="96" width="12" height="12" rx="3" fill="#0d9488"/>',
        '<text x="673" y="106" class="legend">Deterministic Share (0 LLM calls)</text>',
    ]

    # Grid lines at 0%, 25%, 50%, 75%, 100%
    for pct in (0, 25, 50, 75, 100):
        gx = bar_x + bar_w * (pct / 100.0)
        parts.append(
            f'<line x1="{gx:.1f}" y1="{top - 6}" x2="{gx:.1f}" y2="{height - bottom + 6}" '
            'stroke="#e2e8f0" stroke-dasharray="3,3"/>'
        )
        parts.append(
            f'<text x="{gx:.1f}" y="{height - bottom + 24}" text-anchor="middle" class="prompt">{pct}%</text>'
        )

    for idx, row in enumerate(frame.itertuples(index=False)):
        y = top + idx * row_h
        stage = escape(str(row.stage))
        prompt = escape(str(row.prompt_version))
        acc = float(row.accuracy)
        det = float(row.det_share) if not pd.isna(row.det_share) else None
        passed = bool(row.passed)

        acc_w = max(2.0, bar_w * acc)
        parts.append(f'<text x="28" y="{y + 18}" class="stage">{stage}</text>')
        parts.append(f'<text x="28" y="{y + 34}" class="prompt">{prompt}</text>')
        # Accuracy track & bar
        parts.append(f'<rect x="{bar_x}" y="{y + 5}" width="{bar_w}" height="15" rx="4" fill="#eff6ff"/>')
        parts.append(f'<rect x="{bar_x}" y="{y + 5}" width="{acc_w:.1f}" height="15" rx="4" fill="#2563eb"/>')
        parts.append(f'<text x="{bar_x + bar_w + 10}" y="{y + 17}" class="val">{acc * 100:.1f}%</text>')
        # Deterministic share track & bar
        parts.append(f'<rect x="{bar_x}" y="{y + 25}" width="{bar_w}" height="13" rx="4" fill="#f0fdfa"/>')
        if det is not None:
            det_w = max(2.0, bar_w * det) if det > 0 else 0.0
            if det_w > 0:
                parts.append(f'<rect x="{bar_x}" y="{y + 25}" width="{det_w:.1f}" height="13" rx="4" fill="#0d9488"/>')
            det_label = f"{det * 100:.1f}%"
        else:
            det_label = "n/a"
        parts.append(f'<text x="{bar_x + bar_w + 10}" y="{y + 36}" class="prompt">det: {det_label}</text>')

        badge_fill = "#16a34a" if passed else "#dc2626"
        badge_text = "PASS" if passed else "FAIL"
        parts.append(f'<rect x="832" y="{y + 11}" width="58" height="22" rx="11" fill="{badge_fill}"/>')
        parts.append(f'<text x="861" y="{y + 26}" text-anchor="middle" class="badge-text">{badge_text}</text>')

    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def _svg_calls_and_latency(frame: pd.DataFrame, *, mode: str, stamp: str) -> str:
    width = 920
    row_h = 46
    top = 120
    bottom = 44
    height = top + len(frame) * row_h + bottom

    max_calls = max(float(frame["calls_per_item"].max()), 1.0)
    max_p50 = max(float(frame["p50_ms"].max()), 1.0)
    mean_calls = float(frame["calls_per_item"].mean())
    median_p50 = float(frame["p50_ms"].median())

    left_x, panel_w = 155, 290
    right_x = 560

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        "<style>",
        "  text { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; }",
        "  .title { font-size: 19px; font-weight: 700; fill: #0f172a; }",
        "  .subtitle { font-size: 12px; fill: #475569; }",
        "  .col-head { font-size: 12px; font-weight: 700; fill: #334155; }",
        "  .stage { font-size: 13px; font-weight: 700; fill: #0f172a; }",
        "  .val { font-size: 11.5px; font-weight: 600; fill: #1e293b; }",
        "  .muted { font-size: 10.5px; fill: #64748b; }",
        "</style>",
        f'<rect width="{width}" height="{height}" rx="14" fill="#ffffff" stroke="#e2e8f0" stroke-width="1.5"/>',
        '<text x="28" y="36" class="title">LLM Call Budget &amp; Offline p50 Latency by Stage</text>',
        f'<text x="28" y="55" class="subtitle">Mode: {escape(mode)} · Snapshot: {escape(stamp)} '
        f"· Avg calls/item: {mean_calls:.2f} · Median p50: {median_p50:.2f} ms</text>",
        f'<text x="{left_x}" y="94" class="col-head">LLM Calls / Item (lower = cheaper)</text>',
        f'<text x="{right_x}" y="94" class="col-head">p50 Runtime in ms (offline CI speed)</text>',
        f'<line x1="28" y1="104" x2="{width - 28}" y2="104" stroke="#e2e8f0"/>',
    ]

    for idx, row in enumerate(frame.itertuples(index=False)):
        y = top + idx * row_h
        stage = escape(str(row.stage))
        calls = float(row.calls_per_item)
        p50 = float(row.p50_ms)

        calls_w = max(3.0, panel_w * (calls / max_calls)) if calls > 0 else 0.0
        p50_w = max(3.0, panel_w * (p50 / max_p50)) if p50 > 0 else 0.0

        parts.append(f'<text x="28" y="{y + 20}" class="stage">{stage}</text>')
        # Calls bar
        parts.append(f'<rect x="{left_x}" y="{y + 6}" width="{panel_w}" height="18" rx="4" fill="#fef3c7"/>')
        if calls_w > 0:
            parts.append(f'<rect x="{left_x}" y="{y + 6}" width="{calls_w:.1f}" height="18" rx="4" fill="#d97706"/>')
        parts.append(f'<text x="{left_x + panel_w + 10}" y="{y + 19}" class="val">{calls:.3g}</text>')

        # Latency bar
        parts.append(f'<rect x="{right_x}" y="{y + 6}" width="{panel_w}" height="18" rx="4" fill="#ede9fe"/>')
        if p50_w > 0:
            parts.append(f'<rect x="{right_x}" y="{y + 6}" width="{p50_w:.1f}" height="18" rx="4" fill="#7c3aed"/>')
        parts.append(f'<text x="{right_x + panel_w + 10}" y="{y + 19}" class="val">{p50:.3g} ms</text>')

    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def render_benchmark_charts(
    rows: Sequence[BenchmarkRow],
    output_dir: Path,
    *,
    mode: str,
    stamp: str,
) -> BenchmarkChartArtifacts:
    """Export benchmark metrics to CSV and render SVG charts via :mod:`pandas`."""
    frame = build_metrics_frame(rows)
    output_dir.mkdir(parents=True, exist_ok=True)
    charts_dir = output_dir / "charts"
    charts_dir.mkdir(parents=True, exist_ok=True)

    csv_path = output_dir / "metrics_latest.csv"
    frame.to_csv(csv_path, index=False)

    accuracy_chart = charts_dir / "benchmark_accuracy_and_determinism.svg"
    accuracy_chart.write_text(_svg_accuracy_and_determinism(frame, mode=mode, stamp=stamp), encoding="utf-8")

    efficiency_chart = charts_dir / "llm_calls_and_latency.svg"
    efficiency_chart.write_text(_svg_calls_and_latency(frame, mode=mode, stamp=stamp), encoding="utf-8")

    return BenchmarkChartArtifacts(
        csv_path=csv_path,
        accuracy_chart=accuracy_chart,
        efficiency_chart=efficiency_chart,
    )
