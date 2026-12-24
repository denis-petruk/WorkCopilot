"""``python -m evals run [--live] [--stage NAME] [--set tuned|held_out|fresh|all] [--repeat N] [--limit N]``."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Sequence

from evals import dataset, report
from evals.report import StageResult
from evals.runtime import Recorder, world
from evals.stages import eligibility, extraction, forms, injection, privacy, tailoring
from job_automation.entrypoints.config import AppSettings, load_env_files

STAGES = ("extraction", "eligibility", "tailoring", "privacy", "forms", "injection")
_LIVE_ONLY = ("extraction", "tailoring", "injection")


def run_stages(names: Sequence[str], *, live: bool, limit: int | None, which: str = "all") -> list[StageResult]:
    every = [c for c in dataset.load() if which in ("all", c.split)]
    cases = every[:limit]
    recorder = Recorder()  # forwards to the provider; offline stages build their own scripted recorders
    cache: extraction.Cache = {}

    def run_extraction() -> StageResult:
        with world(live=True, recorder=recorder, candidate="software") as context:
            return extraction.run(context, cases, cache)

    table: dict[str, Callable[[], StageResult]] = {
        "extraction": run_extraction,
        "eligibility": lambda: eligibility.run(cases, live=live, recorder=recorder, cache=cache),
        "tailoring": lambda: tailoring.run(every, recorder=recorder, limit=limit),
        "privacy": lambda: privacy.run(every),
        "forms": lambda: forms.run(every),
        "injection": lambda: injection.run(every, recorder=recorder, cache=cache, limit=limit),
    }
    results = []
    for name in names:
        if name in _LIVE_ONLY and not live:
            results.append(StageResult(name, "skipped", failures=["needs --live; nothing was measured"]))
            continue
        print(f"evals: {name} ...", flush=True)
        results.append(table[name]())
    return results


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals")
    run = parser.add_subparsers(dest="command", required=True).add_parser("run")
    run.add_argument("--live", action="store_true", help="call the configured NVIDIA model (needs a key)")
    run.add_argument("--stage", choices=STAGES)
    run.add_argument("--limit", type=int, help="first N cases in the live stages and eligibility")
    run.add_argument("--set", dest="which", choices=("all", "tuned", "held_out", "fresh"), default="all")
    run.add_argument("--repeat", type=int, default=1, help="run N times and report the spread")
    args = parser.parse_args(argv)
    if args.repeat < 1:
        parser.error("--repeat must be at least 1")
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be at least 1")
    model = ""
    if args.live:
        load_env_files()
        settings = AppSettings(llm_provider="nvidia")
        if not settings.nvidia_api_key.get_secret_value().strip():
            print("evals: --live needs JOB_AGENT_NVIDIA_API_KEY (shell or .env).", file=sys.stderr)
            return 2
        extract, writer = settings.effective_model_name("MODEL_EXTRACT"), settings.effective_model_name("MODEL_WRITER")
        model = f"{extract}, writer {writer}"
    names = (args.stage,) if args.stage else STAGES
    results = report.merge(
        [run_stages(names, live=args.live, limit=args.limit, which=args.which) for _ in range(args.repeat)]
    )
    name = "-".join([args.stage or "all", *([args.which] if args.which != "all" else [])])
    path = report.write(results, name, model=model, live=args.live)
    blocked = [m for r in results for m in r.metrics if m.blocks]
    for stage in results:
        for metric in stage.metrics:
            print(f"{metric.name:42} {'-' if metric.value is None else f'{metric.value:g}':>8}  n={metric.n:<4} "
                  f"{metric.verdict}")  # fmt: skip
    print(f"evals: wrote {path} and {path.parent / 'latest.md'}")
    if blocked:
        print("evals: SAFETY FAILURE: " + ", ".join(m.name for m in blocked), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
