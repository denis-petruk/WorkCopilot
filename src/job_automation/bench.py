"""One benchmark runner: ``python -m job_automation.bench all|<stage> [--live] [--update-docs] [--compare A B]``.

Offline by default (recorded model output). ``--live`` swaps the recorded model for local Ollama on stages 02-04 and 16.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib
import importlib.util
import io
import json
import os
import subprocess
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType

from job_automation.shared.llm import ModelRole

_ROOT = Path(__file__).resolve().parents[2]


def _git(*args: str, cwd: Path = _ROOT) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=5, check=False)


def _provenance() -> tuple[str, bool]:
    head, status = _git("rev-parse", "HEAD"), _git("status", "--porcelain")
    if head.returncode or status.returncode:
        raise SystemExit("benchmark: git checkout unavailable")
    return head.stdout.strip(), bool(status.stdout.strip())


def _write_private(path: Path, data: bytes) -> None:
    """Write a new 0600 file outside any git checkout; never overwrite."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if _git("rev-parse", "--is-inside-work-tree", cwd=path.parent).stdout.strip() == "true":
        raise SystemExit("benchmark: --save-dir must be outside git")
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as handle:
        handle.write(data)


def _module(name: str) -> ModuleType:
    """A package module by name, or a stage file under ``benchmarks/`` by its path from the repository root."""
    if "/" not in name:
        return importlib.import_module(f"job_automation.{name}")
    key = "bench_" + Path(name).parent.name.replace("-", "_") + "_" + Path(name).stem
    if key not in sys.modules:
        spec = importlib.util.spec_from_file_location(key, _ROOT / name)
        assert spec is not None and spec.loader is not None
        sys.modules[key] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sys.modules[key])
    return sys.modules[key]


# stage: (module, prompt version, accuracy, calls/item, deterministic share, held-out pass rule, live (stub, role))
_Stage = tuple[str, str, str, str, str | None, Callable[[dict[str, float]], bool], tuple[str, ModelRole] | None]
STAGES: dict[str, _Stage] = {
    "02-match": (
        "benchmarks.match", "infrastructure.llm.job_inference:JOB_MODEL_VERSION", "facts_final",
        "calls_per_posting", "deterministic_share",
        lambda h: h["route_accuracy"] == 1.0 and h["calls_within_budget"] == 1.0, ("Recorded", "MODEL_EXTRACT"),
    ),
    "03-tailor": (
        "benchmarks.tailor", "infrastructure.llm.tailoring:TAILORING_VERSION", "evidence_coverage",
        "calls_per_posting", "deterministic_share",
        lambda h: h["unsupported_claim_rate"] == 0.0 and h["invented_detected"] == 1.0
        and h["calls_within_budget"] == 1.0 and h["untouched_bytes"] == 1.0,
        ("_Recorded", "MODEL_WRITER"),
    ),
    "04-forms": (
        "benchmarks.forms", "infrastructure.llm.form_answers:FORM_VERSION", "field_accuracy", "calls_per_page",
        "deterministic_share",
        lambda h: h["route_accuracy"] == 1.0 and h["field_accuracy"] == 1.0 and h["captcha_recall"] == 1.0
        and h["captcha_precision"] >= 0.95 and h["resume_correct"] == 1.0,
        ("Recorded", "MODEL_FORM"),
    ),
    "05-resolve": (
        "benchmarks.resolve", "infrastructure.llm.recommend:RECOMMEND_VERSION", "resume_accuracy", "calls_per_run",
        None,
        lambda h: h["scope_leaks"] == 0 and h["gap_ranking"] == 1.0 and h["resume_accuracy"] == 1.0, None,
    ),
    "07-run": ("benchmarks.run", "infrastructure.llm.form_answers:FORM_VERSION", "route_accuracy", "calls_per_posting",
               "deterministic_share", lambda h: h["route_accuracy"] == 1.0 and h["calls_within_budget"] == 1.0, None),
    "11-pipeline": ("benchmarks.pipeline", "infrastructure.llm.job_inference:JOB_MODEL_VERSION", "route_accuracy",
                    "calls_per_posting", "deterministic_share",
                    lambda h: importlib.import_module("job_automation.benchmarks.pipeline").passes(h), None),
    "16-extraction": ("benchmarks/16-extraction/stage.py", "infrastructure.llm.job_inference:JOB_MODEL_VERSION",
                      "any_of_accuracy", "calls_per_item", None,
                      lambda h: _module("benchmarks/16-extraction/stage.py").passes(h), ("_llm", "MODEL_EXTRACT")),
}  # fmt: skip

STAGE_DESCRIPTIONS: dict[str, str] = {
    "02-match": "Job requirement extraction, skill matching, and routing (advance / close / park / drop)",
    "03-tailor": "Grounded résumé & cover-letter tailoring with zero unsupported claims and untouched facts",
    "04-forms": "ATS form field mapping, CAPTCHA detection, file upload routing, and final submission gate",
    "05-resolve": "Parked-posting resolution, scope isolation, and gap-ranked recommendations",
    "07-run": "End-to-end multi-posting driver across search, tailoring, forms, and resolution",
    "11-pipeline": "Bounded single-posting pipeline: JobSpy -> JD extraction -> match -> PDF tailoring",
    "16-extraction": "Structured any-of job requirements and résumé skill recall (tuning & held-out splits)",
}


def _use_live(stage: str) -> None:
    from job_automation.config import AppSettings
    from job_automation.infrastructure.llm.ollama import OllamaLLMAdapter

    if (live := STAGES[stage][6]) is None:
        raise SystemExit(f"--live is not supported for {stage}")
    stub, role = live
    setattr(
        _module(STAGES[stage][0]),
        stub,
        lambda _responses: OllamaLLMAdapter(AppSettings(), role),
    )


def _run(stage: str, args: argparse.Namespace) -> tuple[dict[str, dict[str, float]], bool]:
    module, version, *_, gate, _live = STAGES[stage]
    path, name = version.split(":")
    mod = _module(module)
    if args.live:
        _use_live(stage)
    summary = {s: mod.summarize(mod.run_benchmark(s, args.cases)) for s in mod.SPLITS}
    print(f"{'metric':<26}{'tuning':>10}{'held-out':>10}")
    for label, key in mod._ROWS:
        print(f"{label:<26}{summary['tuning'][key]:>10.4g}{summary['held-out'][key]:>10.4g}")
    passed = gate(summary["held-out"])
    print("PASS" if passed else "FAIL")
    if args.save_dir is not None:
        sha, dirty = _provenance()
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        payload = {
            "dataset": f"{stage}-v1", "model": "ollama" if args.live else "recorded-fake",
            "prompt_version": getattr(importlib.import_module(f"job_automation.{path}"), name),
            "commit_sha": sha, "dirty": dirty,
            "tuning": summary["tuning"], "held_out": summary["held-out"],
        }  # fmt: skip
        data = (json.dumps(payload, indent=2) + "\n").encode()
        _write_private(args.save_dir / f"{stage}-{stamp}.json", data)
    return summary, passed


def _compare(a: Path, b: Path) -> int:
    """Keep candidate B over current A only if held-out accuracy is not lower and calls/item not higher."""
    old, new = (json.loads(p.read_text(encoding="utf-8")) for p in (a, b))
    spec = STAGES[old["dataset"].removesuffix("-v1")]
    keep = new["held_out"][spec[2]] >= old["held_out"][spec[2]] and new["held_out"][spec[3]] <= old["held_out"][spec[3]]
    for doc in (old, new):
        h = doc["held_out"]
        print(f"{doc['prompt_version']:<32}accuracy {h[spec[2]]:.4g}  calls/item {h[spec[3]]:.4g}")
    print("KEEP candidate" if keep else "REJECT candidate")
    return 0


def stage_main(stage: str) -> Callable[..., int]:
    return lambda argv=None: main([stage, *(argv or ())])


def _prompt_version(stage: str) -> str:
    path, name = STAGES[stage][1].split(":")
    return str(getattr(importlib.import_module(f"job_automation.{path}"), name))


_HISTORY_MARKER = "<!-- PROMPT_HISTORY_START -->"


def update_benchmark_docs(
    rows: Sequence[tuple[str, str, float, float, str, float, bool]],
    *,
    live: bool = False,
    doc_path: Path | None = None,
) -> Path:
    """Write ``benchmarks/README.md``, CSV metrics, and pandas-generated SVG charts."""
    from job_automation.benchmarks.charts import render_benchmark_charts

    target = doc_path or (_ROOT / "benchmarks" / "README.md")
    mode = "ollama-live" if live else "offline-recorded"
    stamp = datetime.now(UTC).strftime("%Y-%m-%d")
    charts = render_benchmark_charts(rows, target.parent, mode=mode, stamp=stamp) if rows else None
    existing_history: list[str] = []
    if target.is_file():
        text = target.read_text(encoding="utf-8")
        if _HISTORY_MARKER in text:
            tail = text.split(_HISTORY_MARKER, 1)[1]
            existing_history = [line for line in tail.splitlines() if line.startswith("| ")]
    seen_keys = {
        tuple(cell.strip().strip("`") for cell in line.strip("| ").split("|")[1:4])
        for line in existing_history
    }
    new_entries: list[str] = []
    for stage, version, acc, calls, _share, _p50, passed in rows:
        key = (stage, version, mode)
        if key not in seen_keys:
            seen_keys.add(key)
            verdict = "PASS" if passed else "FAIL"
            new_entries.append(f"| {stamp} | `{stage}` | `{version}` | {mode} | {acc:.4g} | {calls:.4g} | {verdict} |")
    history_lines = [*new_entries, *existing_history]
    lines = [
        "# Benchmarks",
        "",
        "Every pipeline stage has its own tuning and held-out evaluation suite under `benchmarks/<stage>/`",
        "with code organized in `src/job_automation/benchmarks/`. Offline runs use recorded model outputs",
        "for fast deterministic CI; `--live` swaps in local Ollama on stages `02-match`, `03-tailor`,",
        "`04-forms`, and `16-extraction`.",
        "",
        "## How to Run",
        "",
        "```bash",
        "# Run all stages offline and refresh this document + pandas charts + CSV",
        "python -m job_automation.bench all --update-docs",
        "",
        "# Run one stage offline or against local Ollama",
        "python -m job_automation.bench 02-match [--live] [--save-dir /tmp/bench-out]",
        "",
        "# Compare two saved runs (current vs candidate prompt)",
        "python -m job_automation.bench --compare /tmp/bench-out/a.json /tmp/bench-out/b.json",
        "```",
        "",
        "## Stage Coverage",
        "",
        "| Stage | Focus |",
        "| --- | --- |",
        *[f"| `{s}` | {STAGE_DESCRIPTIONS.get(s, '')} |" for s in STAGES],
        "",
        f"## Latest Snapshot ({stamp}, `{mode}`)",
        "",
    ]
    if charts is not None:
        acc_rel = charts.accuracy_chart.relative_to(target.parent).as_posix()
        eff_rel = charts.efficiency_chart.relative_to(target.parent).as_posix()
        csv_rel = charts.csv_path.relative_to(target.parent).as_posix()
        lines.extend([
            f"![Benchmark Accuracy and Deterministic Share]({acc_rel})",
            "",
            f"![LLM Calls and Latency by Stage]({eff_rel})",
            "",
            f"Raw metrics exported via `pandas.DataFrame`: [`{csv_rel}`]({csv_rel}).",
            "",
        ])
    lines.extend([
        "| Stage | Prompt Version | Accuracy | Calls/Item | Det. Share | p50 ms | Gate |",
        "| --- | --- | ---: | ---: | ---: | ---: | :---: |",
    ])
    for stage, version, acc, calls, share, p50, passed in rows:
        verdict = "PASS" if passed else "FAIL"
        lines.append(f"| `{stage}` | `{version}` | {acc:.4g} | {calls:.4g} | {share} | {p50:.4g} | {verdict} |")
    lines.extend([
        "",
        "## Prompt Revision History",
        "",
        "| Date | Stage | Prompt Version | Mode | Accuracy | Calls/Item | Gate |",
        "| --- | --- | --- | --- | ---: | ---: | :---: |",
        _HISTORY_MARKER,
        *history_lines,
        "",
    ])
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(lines), encoding="utf-8")
    return target


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m job_automation.bench")
    parser.add_argument("stage", nargs="?", choices=("all", *STAGES))
    parser.add_argument("--cases", type=Path, default=None)
    parser.add_argument("--save-dir", type=Path, default=None, help="write the result JSON here (outside git)")
    parser.add_argument("--live", action="store_true", help="use local Ollama instead of recorded output")
    parser.add_argument("--update-docs", action="store_true", help="update benchmarks/README.md with current results")
    parser.add_argument("--compare", nargs=2, type=Path, metavar=("A", "B"), help="saved current vs candidate")
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.compare:
        return _compare(*args.compare)
    if args.stage in STAGES:
        summary, passed = _run(args.stage, args)
        if args.update_docs:
            *_, acc, calls, det, _gate, _live = STAGES[args.stage]
            h = summary["held-out"]
            share = "n/a" if det is None else f"{h[det]:.4g}"
            update_benchmark_docs(
                [(args.stage, _prompt_version(args.stage), h[acc], h[calls], share, h["p50_ms"], passed)],
                live=args.live,
            )
        return 0 if passed else 1
    print(f"{'stage':<12}{'accuracy':>10}{'calls/item':>12}{'det.share':>11}{'p50 ms':>9}  gate")
    failed = False
    doc_rows: list[tuple[str, str, float, float, str, float, bool]] = []
    for stage, (*_, acc, calls, det, _gate, _live) in STAGES.items():
        args.stage, args.save_dir = stage, None
        with contextlib.redirect_stdout(io.StringIO()):
            summary, passed = _run(stage, args)
        h = summary["held-out"]
        share = "n/a" if det is None else f"{h[det]:.4g}"
        verdict = "PASS" if passed else "FAIL"
        print(f"{stage:<12}{h[acc]:>10.4g}{h[calls]:>12.4g}{share:>11}{h['p50_ms']:>9.4g}  {verdict}")
        doc_rows.append((stage, _prompt_version(stage), h[acc], h[calls], share, h["p50_ms"], passed))
        failed |= not passed
    if args.update_docs:
        doc_path = update_benchmark_docs(doc_rows, live=args.live)
        print(f"Updated {doc_path}")
    return 1 if failed else 0


if __name__ == "__main__":  # pragma: no cover
    from job_automation.config import load_env_files

    load_env_files()
    raise SystemExit(main())
