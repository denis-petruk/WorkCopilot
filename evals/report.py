"""Stage results, threshold checks and the two result files."""

from __future__ import annotations

import json
import platform
import subprocess
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from evals.thresholds import THRESHOLDS
from job_automation.infrastructure.llm.form_answers import FORM_VERSION
from job_automation.infrastructure.llm.form_open_writer import FORM_OPEN_WRITER_VERSION
from job_automation.infrastructure.llm.job_inference import JOB_MODEL_VERSION
from job_automation.jobs.domain.policies import MATCHER_VERSION
from job_automation.tailoring.domain.documents import RESUME_RENDERER_VERSION, TAILORING_VERSION

RESULTS = Path(__file__).parent / "results"


@dataclass
class Metric:
    name: str
    value: float | None
    n: int

    @property
    def verdict(self) -> str:
        limit = THRESHOLDS.get(self.name)
        if limit is None:
            return "info"
        if self.value is None:
            return "NOT MEASURED"
        good = self.value >= limit.value if limit.op == ">=" else self.value <= limit.value
        return "pass" if good else "FAIL"

    @property
    def blocks(self) -> bool:
        limit = THRESHOLDS.get(self.name)
        return limit is not None and limit.safety and self.verdict != "pass"


@dataclass
class StageResult:
    stage: str
    mode: str  # "offline", "live" or "skipped"
    metrics: list[Metric] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    usage: dict[str, float] = field(default_factory=dict)
    details: dict[str, Any] = field(default_factory=dict)


def ratio(part: int, whole: int) -> float | None:
    return None if not whole else round(part / whole, 3)


def versions(model: str, live: bool) -> dict[str, str]:
    try:
        root = Path(__file__).parents[1]
        commit = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        commit = "unknown"
    return {
        "model": model if live else "none (scripted offline transport)",
        "commit": commit, "python": platform.python_version(), "extraction_prompt": JOB_MODEL_VERSION,
        "matcher": MATCHER_VERSION, "tailoring_prompt": TAILORING_VERSION, "renderer": RESUME_RENDERER_VERSION,
        "form_prompt": FORM_VERSION, "open_writer_prompt": FORM_OPEN_WRITER_VERSION,
    }  # fmt: skip


def _markdown(stages: Sequence[StageResult], meta: dict[str, str], stamp: str) -> str:
    intro = "Synthetic data only. How to read this: [README](../README.md)."
    lines = [f"# Evaluation results, {stamp}", "", intro, ""]
    lines += [f"- {k}: {v}" for k, v in meta.items()]
    columns = ("Stage", "Mode", "Metric", "Value", "n", "Threshold", "Verdict")
    lines += ["", f"| {' | '.join(columns)} |", "|" + " --- |" * len(columns)]
    for stage in stages:
        if not stage.metrics:
            lines.append(f"| {stage.stage} | {stage.mode} | (not run) | - | 0 | - | NOT MEASURED |")
        for m in stage.metrics:
            limit = THRESHOLDS.get(m.name)
            rule = "-" if limit is None else f"{limit.op} {limit.value:g}{' (safety)' if limit.safety else ''}"
            value = "-" if m.value is None else f"{m.value:g}"
            lines.append(f"| {stage.stage} | {stage.mode} | {m.name} | {value} | {m.n} | {rule} | {m.verdict} |")
    used = [s for s in stages if s.mode == "live"]
    if used:
        lines += ["", "## Calls", ""]
        lines += [f"- {s.stage}: " + ", ".join(f"{k} {v:g}" for k, v in s.usage.items()) for s in used]
    lines += ["", "## Failures", ""]
    failures = [f"- **{s.stage}**: {f}" for s in stages for f in s.failures]
    lines += failures or ["None recorded."]
    return "\n".join(lines) + "\n"


def write(stages: Sequence[StageResult], name: str, *, model: str, live: bool, folder: Path = RESULTS) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y-%m-%d")
    meta = versions(model, live)
    payload = {
        "date": stamp, "versions": meta,
        "stages": [
            {**asdict(s), "metrics": [{**asdict(m), "verdict": m.verdict} for m in s.metrics]} for s in stages
        ],
    }  # fmt: skip
    path = folder / f"{stamp}-{name}.json"
    path.write_text(json.dumps(payload, indent=1) + "\n", encoding="utf-8")
    (folder / "latest.md").write_text(_markdown(stages, meta, stamp), encoding="utf-8")
    return path
