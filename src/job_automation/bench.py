"""One benchmark runner: ``python -m job_automation.bench all|<stage> [--live] [--compare A B]``.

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
        "match_benchmark", "infrastructure.llm.job_inference:JOB_MODEL_VERSION", "facts_final",
        "calls_per_posting", "deterministic_share",
        lambda h: h["route_accuracy"] == 1.0 and h["calls_within_budget"] == 1.0, ("Recorded", "MODEL_EXTRACT"),
    ),
    "03-tailor": (
        "tailor_benchmark", "infrastructure.llm.tailoring:TAILORING_VERSION", "evidence_coverage",
        "calls_per_posting", "deterministic_share",
        lambda h: h["unsupported_claim_rate"] == 0.0 and h["invented_detected"] == 1.0
        and h["calls_within_budget"] == 1.0 and h["untouched_bytes"] == 1.0,
        ("_Recorded", "MODEL_WRITER"),
    ),
    "04-forms": (
        "form_benchmark", "infrastructure.llm.form_answers:FORM_VERSION", "field_accuracy", "calls_per_page",
        "deterministic_share",
        lambda h: h["route_accuracy"] == 1.0 and h["field_accuracy"] == 1.0 and h["captcha_recall"] == 1.0
        and h["captcha_precision"] >= 0.95 and h["resume_correct"] == 1.0,
        ("Recorded", "MODEL_FORM"),
    ),
    "05-resolve": (
        "resolve_benchmark", "infrastructure.llm.recommend:RECOMMEND_VERSION", "resume_accuracy", "calls_per_run",
        None,
        lambda h: h["scope_leaks"] == 0 and h["gap_ranking"] == 1.0 and h["resume_accuracy"] == 1.0, None,
    ),
    "07-run": ("run_benchmark", "infrastructure.llm.form_answers:FORM_VERSION", "route_accuracy", "calls_per_posting",
               "deterministic_share", lambda h: h["route_accuracy"] == 1.0 and h["calls_within_budget"] == 1.0, None),
    "11-pipeline": ("pipeline_benchmark", "infrastructure.llm.job_inference:JOB_MODEL_VERSION", "route_accuracy",
                    "calls_per_posting", "deterministic_share",
                    lambda h: importlib.import_module("job_automation.pipeline_benchmark").passes(h), None),
    "16-extraction": ("benchmarks/16-extraction/stage.py", "infrastructure.llm.job_inference:JOB_MODEL_VERSION",
                      "any_of_accuracy", "calls_per_item", None,
                      lambda h: _module("benchmarks/16-extraction/stage.py").passes(h), ("_llm", "MODEL_EXTRACT")),
}  # fmt: skip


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


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m job_automation.bench")
    parser.add_argument("stage", nargs="?", choices=("all", *STAGES))
    parser.add_argument("--cases", type=Path, default=None)
    parser.add_argument("--save-dir", type=Path, default=None, help="write the result JSON here (outside git)")
    parser.add_argument("--live", action="store_true", help="use local Ollama instead of recorded output")
    parser.add_argument("--compare", nargs=2, type=Path, metavar=("A", "B"), help="saved current vs candidate")
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.compare:
        return _compare(*args.compare)
    if args.stage in STAGES:
        return 0 if _run(args.stage, args)[1] else 1
    print(f"{'stage':<12}{'accuracy':>10}{'calls/item':>12}{'det.share':>11}{'p50 ms':>9}  gate")
    failed = False
    for stage, (*_, acc, calls, det, _gate, _live) in STAGES.items():
        args.stage, args.save_dir = stage, None
        with contextlib.redirect_stdout(io.StringIO()):
            summary, passed = _run(stage, args)
        h = summary["held-out"]
        share = "n/a" if det is None else f"{h[det]:.4g}"
        verdict = "PASS" if passed else "FAIL"
        print(f"{stage:<12}{h[acc]:>10.4g}{h[calls]:>12.4g}{share:>11}{h['p50_ms']:>9.4g}  {verdict}")
        failed |= not passed
    return 1 if failed else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
