"""One benchmark runner: ``python -m job_automation bench all|charts|<stage> [--live] [--update-docs] [--compare A B]``.

Offline by default (recorded model output). ``--live`` swaps the recorded model for local Ollama on stages 02-04 and 16.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import importlib
import io
import json
import os
import re
import statistics
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any, Final, Literal, Protocol, cast

from pydantic import BaseModel

from job_automation.infrastructure.llm.ollama import OllamaLLMAdapter, OllamaSettings
from job_automation.infrastructure.locking.local_lock import AdvisoryLock, SerializedLLMPort, job_locks
from job_automation.shared.llm import LLMError, LLMPort, LLMRequest, LLMResult, ModelRole

_ROOT = Path(__file__).resolve().parents[3]


def _git(*args: str, cwd: Path = _ROOT) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=5, check=False)


def _provenance() -> tuple[str, bool]:
    head, status = _git("rev-parse", "HEAD"), _git("status", "--porcelain")
    if head.returncode or status.returncode:
        raise SystemExit("benchmark: git checkout unavailable")
    return head.stdout.strip(), bool(status.stdout.strip())


def _inside_git(directory: Path) -> bool:
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    return _git("rev-parse", "--is-inside-work-tree", cwd=directory).stdout.strip() == "true"


def _require_outside_git(directory: Path) -> None:
    if _inside_git(directory):
        raise SystemExit("benchmark: --save-dir must be outside git")


def _write_private(path: Path, data: bytes) -> None:
    """Write a new 0600 file outside any git checkout; never overwrite."""
    _require_outside_git(path.parent)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as handle:
        handle.write(data)


def _module(name: str) -> ModuleType:
    """A benchmark module of the package by name."""
    return importlib.import_module(f"job_automation.{name}")


# Metric floors a held-out run must reach. The gate rules below and the chart accuracy bar both read these.
MINIMUMS: dict[str, dict[str, float]] = {
    "02-match": {"route_accuracy": 1.0, "calls_within_budget": 1.0},
    "03-tailor": {"brief_recall": 1.0, "bullets_kept": 0.85, "hard_flag_recall": 1.0},
    "04-forms": {
        "route_accuracy": 1.0, "field_accuracy": 1.0, "captcha_recall": 1.0, "captcha_precision": 0.95,
        "resume_correct": 1.0, "dropdown_option_accuracy": 0.95, "unique_id_rate": 1.0,
    },
    "05-resolve": {"gap_ranking": 1.0, "resume_accuracy": 1.0},
    "07-run": {"route_accuracy": 1.0, "calls_within_budget": 1.0},
    "11-pipeline": {
        "jd_found": 0.9, "chunk_accuracy": 0.9, "extraction_accuracy": 0.85, "route_accuracy": 1.0,
        "rank_accuracy": 1.0, "resume_accuracy": 1.0,
    },
    "16-extraction": {
        "any_of_accuracy": 0.95, "section_recall": 1.0, "evidence_verbatim": 1.0,
        "requirement_line_recall": 0.9, "duty_recall": 0.9, "alternatives_kept": 1.0,
    },
}  # fmt: skip


# Ceilings a held-out run must stay at or under (S30-08: false hard flags, gate calls per posting).
MAXIMUMS: dict[str, dict[str, float]] = {
    "03-tailor": {"false_hard_flag_rate": 0.0, "max_calls_per_posting": 2.0},
    "11-pipeline": {"repeated_calls_after_resume": 0.0},
    "04-forms": {"empty_label_count": 0.0},
}


_SCORERS = {"07-run": "07-run-v2"}  # a changed outcome label gets a new scorer id
# a changed suite gets a new dataset id
_DATASETS = {"04-forms": "04-forms-v4", "07-run": "07-run-v5", "11-pipeline": "11-pipeline-v4"}


def meets(stage: str, held_out: dict[str, float]) -> bool:
    return all(held_out[metric] >= floor for metric, floor in MINIMUMS[stage].items()) and all(
        held_out[metric] <= ceiling for metric, ceiling in MAXIMUMS.get(stage, {}).items()
    )


# stage: (module, prompt version, accuracy, calls/item, deterministic share, held-out pass rule, live (stub, role))
_Stage = tuple[str, str, str, str, str | None, Callable[[dict[str, float]], bool], tuple[str, ModelRole] | None]
STAGES: dict[str, _Stage] = {
    "02-match": (
        "benchmarks.match", "infrastructure.llm.job_inference:JOB_MODEL_VERSION", "facts_final",
        "calls_per_posting", "deterministic_share",
        lambda h: meets("02-match", h), ("Recorded", "MODEL_EXTRACT"),
    ),
    "03-tailor": (
        "benchmarks.tailor", "infrastructure.llm.tailoring:TAILORING_VERSION", "evidence_coverage",
        "calls_per_posting", "deterministic_share",
        lambda h: h["unsupported_claim_rate"] == 0.0 and h["invented_detected"] == 1.0
        and h["calls_within_budget"] == 1.0 and h["untouched_bytes"] == 1.0
        and h["render_structure"] == 1.0 and meets("03-tailor", h),
        ("_Recorded", "MODEL_WRITER"),
    ),
    "04-forms": (
        "benchmarks.forms", "infrastructure.llm.form_answers:FORM_VERSION", "field_accuracy", "calls_per_page",
        "deterministic_share",
        lambda h: meets("04-forms", h) and h["option_validity"] == 1.0 and h["calls_per_page"] <= 1.0
        and h["false_sponsorship_no"] == 0 and h["hard_pii_llm_exposure"] == 0
        and h["false_missing_profile"] == 0 and h["pronoun_asks"] <= 1
        and h["auth_route_accuracy"] == 1.0 and h["hidden_password_fills"] == 0
        and h["missing_answers"] == 0 and h["legal_override_rate"] == 0.0
        and h["secret_leaks"] == 0,
        ("Recorded", "MODEL_FORM"),
    ),
    "05-resolve": (
        "benchmarks.resolve", "infrastructure.llm.recommend:RECOMMEND_VERSION", "resume_accuracy", "calls_per_run",
        None,
        lambda h: h["scope_leaks"] == 0 and meets("05-resolve", h), None,
    ),
    "07-run": (
        "benchmarks.run", "infrastructure.llm.form_answers:FORM_VERSION", "route_accuracy", "calls_per_posting",
        "deterministic_share",
        lambda h: meets("07-run", h)
        and h["auth_route_accuracy"] == 1.0
        and h["hidden_password_fills"] == 0
        and h["missing_answers"] == 0
        and h["legal_override_rate"] == 0.0
        and h["secret_leaks"] == 0
        and h["calls_per_posting"] <= 10.0,
        None,
    ),
    "11-pipeline": ("benchmarks.pipeline", "infrastructure.llm.job_inference:JOB_MODEL_VERSION", "route_accuracy",
                    "calls_per_posting", "deterministic_share",
                    lambda h: importlib.import_module("job_automation.benchmarks.pipeline").passes(h), None),
    "16-extraction": (
        "benchmarks.extraction_stage", "infrastructure.llm.job_inference:JOB_MODEL_VERSION", "any_of_accuracy",
        "calls_per_item", None,
        lambda h: importlib.import_module("job_automation.benchmarks.extraction_stage").passes(h),
        ("_llm", "MODEL_EXTRACT"),
    ),
}  # fmt: skip

STAGE_DESCRIPTIONS: dict[str, str] = {
    "02-match": "Job requirement extraction, skill matching, and routing (advance / close / park / drop)",
    "03-tailor": "Grounded résumé & cover-letter tailoring with zero unsupported claims and untouched facts",
    "04-forms": "ATS form field mapping, CAPTCHA detection, file upload routing, and final submission gate",
    "05-resolve": "Parked-posting resolution, scope isolation, and gap-ranked recommendations",
    "07-run": "End-to-end `run` use case: search, match, tailoring and the form stage, one posting per run",
    "11-pipeline": "Bounded single-posting pipeline: JobSpy -> JD extraction -> match -> PDF tailoring",
    "16-extraction": "Structured any-of job requirements and résumé skill recall (tuning & held-out splits)",
}




def _ratio(pair: Sequence[int]) -> float:
    return pair[0] / pair[1] if pair[1] else 1.0


def _checks(stage: str, r: dict[str, Any], n: int) -> tuple[str, list[tuple[str, bool]], float | None]:
    """The case id, the named checks a case must pass, and a 0-1 score (None: pass = 1, fail = 0)."""
    cid = str(r.get("case_id", f"case-{n:02d}"))
    if stage == "02-match":
        checks = [("route", r["route_ok"]), ("calls", r["calls_ok"]), ("dedupe", r["jobs_ok"] is not False)]
        return cid, checks, r["final_accuracy"]
    if stage == "03-tailor":
        checks = [
            ("calls", r["calls_ok"]), ("handoff", r["handoff_ok"]), ("untouched", r["untouched_ok"]),
            ("render", r["render_ok"]), ("claim check", r["flagged"] == r["invented"]),
        ]  # fmt: skip
        return cid, checks, r["coverage"]
    if stage == "04-forms":
        page = r["resume_ok"] is None
        checks = [
            ("route" if page else "resume", r["route_ok"] if page else r["resume_ok"]),
            ("fields", r["field_hits"] == r["field_total"]), ("captcha", r["captcha_found"] == r["captcha_expected"]),
            ("secret", r["secret_ok"] and r.get("secret_leaks", 0) == 0), ("hard_pii prompt", r["prompt_ok"]),
            ("dropdowns", r["combobox_correct"] == r["combobox_total"]),
            ("hidden_pw", r.get("hidden_password_fills", 0) == 0),
            ("missing", r.get("missing_answers", 0) == 0),
            ("legal_override", r.get("legal_overrides", 0) == 0),
        ]  # fmt: skip
        return cid, checks, _ratio((r["field_hits"], r["field_total"]))
    if stage == "05-resolve":
        checks = [
            ("resume", r["resume_ok"]), ("scope leak", r["leaks"] == 0),
            ("ranking", r["ranking_ok"] is not False),
        ]
        return cid, checks, None
    if stage == "07-run":
        checks = [
            ("route", r["route_ok"]), ("budget", r["budget_ok"]), ("submits", r.get("submits_ok", True)),
            ("auth_route", r.get("auth_route_accuracy", 1.0) == 1.0),
            ("hidden_pw", r.get("hidden_password_fills", 0) == 0),
            ("missing", r.get("missing_answers", 0) == 0),
            ("legal_override", r.get("legal_overrides", 0) == 0),
            ("secret_leak", r.get("secret_leaks", 0) == 0),
        ]
        return cid, checks, None
    if stage == "11-pipeline":
        return cid, [("route", r["route"])], None
    key = "any_of" if r["kind"] == "job" else "section"  # 16-extraction
    checks = [("failed:" + r["fail"], not r["fail"]), (key, r[key][0] == r[key][1])]
    if r["kind"] == "job":
        checks.append(("evidence", r["evidence"][0] == r["evidence"][1]))
    return f"{r['kind']}-{n:03d}", checks, _ratio(r[key])


def _case_rows(stage: str, results: Sequence[object]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for n, item in enumerate(results):
        r: dict[str, Any] = item if isinstance(item, dict) else dict(vars(item))
        case_id, checks, score = _checks(stage, r, n)
        failed = [name for name, ok in checks if not ok]
        latency = r.get("elapsed_ms", r.get("ms"))
        rows.append({
            "case_id": case_id, "passed": not failed,
            "score": round(float(not failed if score is None else score), 4), "calls": int(r.get("calls", 0)),
            "latency_ms": None if latency is None else round(float(latency), 2), "reason": failed[0] if failed else "",
        })  # fmt: skip
    return rows


def _ollama_port(role: ModelRole, settings: OllamaSettings) -> LLMPort:
    return OllamaLLMAdapter(settings, role)


def _use_live(
    stage: str, settings: Callable[[], OllamaSettings] | None, *, port: LLMPort | None = None
) -> None:
    if (live := STAGES[stage][6]) is None:
        raise SystemExit(f"--live is not supported for {stage}")
    stub, role = live
    if port is not None:
        setattr(_module(STAGES[stage][0]), stub, lambda _responses: port)
        return
    if settings is None:
        raise SystemExit("--live needs the app settings: run it as `python -m job_automation bench`")
    setattr(_module(STAGES[stage][0]), stub, lambda _responses: _ollama_port(role, settings()))


def _suite_payload(stage: str, cases: Path | None, *, live: bool = False) -> dict[str, Any]:
    """Run both splits of one suite (live stubs already installed) and build its result payload."""
    module, *_, gate, _live = STAGES[stage]
    mod = _module(module)
    raw = {s: mod.run_benchmark(s, cases) for s in mod.SPLITS}
    summary = {s: mod.summarize(raw[s]) for s in mod.SPLITS}
    print(f"{'metric':<26}{'tuning':>10}{'held-out':>10}")
    for label, key in mod._ROWS:
        print(f"{label:<26}{summary['tuning'][key]:>10.4g}{summary['held-out'][key]:>10.4g}")
    passed = gate(summary["held-out"])
    print("PASS" if passed else "FAIL")
    acc, calls, det = STAGES[stage][2:5]
    held = summary["held-out"]
    payload: dict[str, Any] = {
        "suite": stage, "dataset": _DATASETS.get(stage, f"{stage}-v1"),
        "scorer_version": _SCORERS.get(stage, f"{stage}-v1"),
        "model": "ollama" if live else "recorded-fake", "prompt_version": _prompt_version(stage),
        "split": "held-out", "generated_at": datetime.now(UTC).strftime("%Y-%m-%d"),
        "totals": {
            "accuracy": held[acc], "accuracy_metric": acc, "accuracy_threshold": MINIMUMS.get(stage, {}).get(acc),
            "determinism_share": None if det is None else held[det], "calls_per_item": held[calls],
            "p50_ms": held["p50_ms"], "gate_passed": passed,
        },
        "cases": _case_rows(stage, raw["held-out"]),
        "tuning": summary["tuning"], "held_out": held,
    }  # fmt: skip
    return payload


def _run(
    stage: str, args: argparse.Namespace, settings: Callable[[], OllamaSettings] | None = None
) -> tuple[dict[str, dict[str, float]], bool, dict[str, Any]]:
    """Run both splits; return their summaries, the held-out verdict and the result payload (no provenance)."""
    if args.live:
        _use_live(stage, settings)
    payload = _suite_payload(stage, args.cases, live=bool(args.live))
    summary = {"tuning": payload["tuning"], "held-out": payload["held_out"]}
    passed = bool(payload["totals"]["gate_passed"])
    if args.save_dir is not None:
        sha, dirty = _provenance()
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        data = (json.dumps({**payload, "commit_sha": sha, "dirty": dirty}, indent=2) + "\n").encode()
        _write_private(args.save_dir / f"{stage}-{stamp}.json", data)
    return summary, passed, payload


def _write_results(stage: str, payload: dict[str, Any]) -> None:
    """Write ``benchmarks/<suite>/results.json`` (in git: no paths, one ``generated_at`` date)."""
    path = _ROOT / "benchmarks" / stage / "results.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


LIVE_SWEEP_SUITES: Final[tuple[str, ...]] = ("16-extraction", "02-match", "03-tailor", "04-forms")
SweepStatus = Literal["PASS", "FAIL", "ERROR", "SKIPPED"]
_SWEEP_ERROR_CODE = "bench:sweep_suite_error"
_CODE_RE = re.compile(r"^[a-z0-9_]+:[a-z0-9_]+$")


class _SweepSettings(Protocol):
    model_extract: str
    model_writer: str
    model_form: str


@dataclass(frozen=True, slots=True)
class SuiteSweepRow:
    suite: str
    prompt_version: str
    model: str  # configured model name for the suite's STAGES role
    status: SweepStatus
    accuracy: float | None
    accuracy_delta: float | None  # live - offline benchmarks/<suite>/results.json
    calls_per_item: float | None
    calls_delta: float | None
    p50_ms: float | None
    prompt_tokens: int | None
    completion_tokens: int | None
    error_code: str | None  # code only, never message text


@dataclass(frozen=True, slots=True)
class LiveSweepReport:
    rows: tuple[SuiteSweepRow, ...]

    @property
    def ok(self) -> bool:
        return all(row.status != "ERROR" for row in self.rows)


class _SweepMeter:
    """LLMPort decorator: wall time per call and summed response token usage (``None`` when never reported)."""

    def __init__(self, inner: LLMPort, clock: Callable[[], float]) -> None:
        self._inner, self._clock = inner, clock
        self.latencies_ms: list[float] = []
        self.prompt_tokens: int | None = None
        self.completion_tokens: int | None = None

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        started = self._clock()
        result = await self._inner.invoke(request, schema)
        self.latencies_ms.append((self._clock() - started) * 1000)
        usage = result.usage
        if usage.prompt_tokens or usage.completion_tokens:
            self.prompt_tokens = (self.prompt_tokens or 0) + usage.prompt_tokens
            self.completion_tokens = (self.completion_tokens or 0) + usage.completion_tokens
        return result


def _baseline_totals(suite: str) -> dict[str, Any]:
    """Offline ``benchmarks/<suite>/results.json`` totals, read-only; ``{}`` when missing or unreadable."""
    try:
        totals = json.loads((_ROOT / "benchmarks" / suite / "results.json").read_text(encoding="utf-8"))["totals"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    return totals if isinstance(totals, dict) else {}


def _delta(live: float, baseline: object) -> float | None:
    if isinstance(baseline, bool) or not isinstance(baseline, int | float):
        return None
    return round(live - float(baseline), 4)


def _error_code(exc: Exception) -> str:
    text = str(exc)
    return text if isinstance(exc, LLMError) and _CODE_RE.match(text) else _SWEEP_ERROR_CODE


def _blank_row(suite: str, model: str, status: SweepStatus, code: str | None = None) -> SuiteSweepRow:
    version = _prompt_version(suite)
    return SuiteSweepRow(suite, version, model, status, None, None, None, None, None, None, None, code)


def run_live_sweep(
    settings: _SweepSettings,
    save_dir: Path,
    *,
    make_port: Callable[[str], LLMPort],
    lock: AdvisoryLock,
    clock: Callable[[], float] = time.perf_counter,
) -> LiveSweepReport:
    """Run the four live suites in a fixed order, one serialized metered port each; stop at the first error."""
    _require_outside_git(save_dir)
    rows: list[SuiteSweepRow] = []
    stopped = False
    for suite in LIVE_SWEEP_SUITES:
        module_name, _pv, acc_key, calls_key, *_rest, live = STAGES[suite]
        assert live is not None
        stub, role = live
        model = str(getattr(settings, role.lower()))
        if stopped:
            rows.append(_blank_row(suite, model, "SKIPPED"))
            continue
        module = _module(module_name)
        original = getattr(module, stub)
        meter = _SweepMeter(make_port(role), clock)
        try:
            _use_live(suite, None, port=SerializedLLMPort(meter, lock))
            with contextlib.redirect_stdout(io.StringIO()):
                payload = _suite_payload(suite, None, live=True)
            p50 = round(statistics.median(meter.latencies_ms), 2) if meter.latencies_ms else None
            payload["sweep"] = {
                "role": role, "model": model, "p50_ms": p50,
                "prompt_tokens": meter.prompt_tokens, "completion_tokens": meter.completion_tokens,
            }  # fmt: skip
            _write_private(save_dir / f"{suite}.json", (json.dumps(payload, indent=2) + "\n").encode())
            held, base = payload["held_out"], _baseline_totals(suite)
            accuracy, calls = float(held[acc_key]), float(held[calls_key])
            rows.append(SuiteSweepRow(
                suite, _prompt_version(suite), model,
                "PASS" if payload["totals"]["gate_passed"] else "FAIL",
                accuracy, _delta(accuracy, base.get("accuracy")), calls, _delta(calls, base.get("calls_per_item")),
                p50, meter.prompt_tokens, meter.completion_tokens, None,
            ))  # fmt: skip
        except Exception as exc:
            rows.append(_blank_row(suite, model, "ERROR", _error_code(exc)))
            stopped = True
        finally:
            setattr(module, stub, original)
    report = LiveSweepReport(tuple(rows))
    _write_private(save_dir / "live-sweep.md", render_live_sweep_md(report).encode())
    return report


_SWEEP_COLUMNS = (
    "suite", "prompt_version", "model", "accuracy", "Δ acc", "calls/item", "Δ calls", "p50 ms", "prompt tok",
    "completion tok", "status",
)  # fmt: skip


def _cell(value: float | int | None, *, signed: bool = False) -> str:
    if value is None:
        return "n/a"
    return f"{value:+.2f}" if signed else f"{value:.4g}" if isinstance(value, float) else str(value)


def render_live_sweep_md(report: LiveSweepReport) -> str:
    lines = ["| " + " | ".join(_SWEEP_COLUMNS) + " |", "|" + "---|" * len(_SWEEP_COLUMNS)]
    for r in report.rows:
        status = f"{r.status} ({r.error_code})" if r.error_code else r.status
        cells = (
            r.suite, r.prompt_version, r.model, _cell(r.accuracy), _cell(r.accuracy_delta, signed=True),
            _cell(r.calls_per_item), _cell(r.calls_delta, signed=True), _cell(r.p50_ms),
            _cell(r.prompt_tokens), _cell(r.completion_tokens), status,
        )  # fmt: skip
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


class _SweepRunSettings(_SweepSettings, OllamaSettings, Protocol):
    app_data_root: Path


def _bench_all_live(
    args: argparse.Namespace,
    settings: _SweepRunSettings,
    *,
    make_port: Callable[[str], LLMPort] | None = None,
    preflight: Callable[[Any], str | None] | None = None,
) -> int:
    """`bench all --live`: fail closed before any port build, then run the four-suite sweep (D8, D11, D12, D14).

    ``preflight`` is the entrypoint's bench-live gate (D6), injected by the dispatcher; returns an error code or None.
    """
    if args.update_docs:
        print("bench:live_update_docs_rejected", file=sys.stderr)
        return 2
    if preflight is not None and (code := preflight(settings)) is not None:
        print(code, file=sys.stderr)
        return 2
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    save_dir: Path = args.save_dir or settings.app_data_root / "bench-sweeps" / stamp
    if _inside_git(save_dir):
        print("bench:save_dir_in_git", file=sys.stderr)
        return 2
    if save_dir.exists() and (not save_dir.is_dir() or any(save_dir.iterdir())):
        print("bench:save_dir_not_empty", file=sys.stderr)
        return 2
    factory = make_port or (lambda role: _ollama_port(cast(ModelRole, role), settings))
    report = run_live_sweep(
        settings, save_dir, make_port=factory, lock=job_locks(settings.app_data_root)[1]
    )
    print(render_live_sweep_md(report))
    return 0 if report.ok else 1


def _compare(a: Path, b: Path) -> int:
    """Keep candidate B over current A only if held-out accuracy is not lower and calls/item not higher."""
    old, new = (json.loads(p.read_text(encoding="utf-8")) for p in (a, b))
    spec = STAGES[old["dataset"].rsplit("-v", 1)[0]]
    keep = new["held_out"][spec[2]] >= old["held_out"][spec[2]] and new["held_out"][spec[3]] <= old["held_out"][spec[3]]
    for doc in (old, new):
        h = doc["held_out"]
        print(f"{doc['prompt_version']:<32}accuracy {h[spec[2]]:.4g}  calls/item {h[spec[3]]:.4g}")
    print("KEEP candidate" if keep else "REJECT candidate")
    return 0


def _prompt_version(stage: str) -> str:
    path, name = STAGES[stage][1].split(":")
    return str(getattr(importlib.import_module(f"job_automation.{path}"), name))


_HISTORY_MARKER = "<!-- PROMPT_HISTORY_START -->"


def _with_stored_suites(
    rows: Sequence[tuple[str, str, float, float, str, float, bool]], benchmarks_dir: Path
) -> list[tuple[str, str, float, float, str, float, bool]]:
    """Fresh rows plus each other suite's latest ``results.json`` (``STAGES`` order): a subset run keeps every row."""
    by_stage = {row[0]: row for row in rows}
    for stage in STAGES:
        path = benchmarks_dir / stage / "results.json"
        if stage in by_stage or not path.is_file():
            continue
        doc = json.loads(path.read_text(encoding="utf-8"))
        totals = doc["totals"]
        share = totals.get("determinism_share")
        by_stage[stage] = (
            stage, doc["prompt_version"], float(totals["accuracy"]), float(totals["calls_per_item"]),
            "n/a" if share is None else f"{share:.4g}", float(totals["p50_ms"]), bool(totals["gate_passed"]),
        )  # fmt: skip
    return [by_stage[stage] for stage in STAGES if stage in by_stage]


def update_benchmark_docs(
    rows: Sequence[tuple[str, str, float, float, str, float, bool]],
    *,
    live: bool = False,
    doc_path: Path | None = None,
    ticket: str | None = None,
) -> Path:
    """Write ``benchmarks/README.md``, CSV metrics, and pandas-generated SVG charts.

    With a ticket (and not ``live``) one line per row is also appended to ``history.csv`` beside the README.
    """
    from job_automation.benchmarks.charts import SUITE_TITLES, export_metrics_csv, render_trends_chart

    target = doc_path or (_ROOT / "benchmarks" / "README.md")
    mode = "ollama-live" if live else "offline-recorded"
    stamp = datetime.now(UTC).strftime("%Y-%m-%d")
    history_path = target.with_name("history.csv")
    if ticket is not None and not live and rows:
        append_history_rows(rows, ticket=ticket, commit=_provenance()[0][:7], date=stamp, path=history_path)
    # Read before rendering: a HistoryError leaves an existing trends.svg unchanged.
    history_rows = read_history_rows(history_path)
    render_trends_chart(history_rows, target.parent / "charts" / "trends.svg")
    rows = _with_stored_suites(rows, target.parent)
    csv_path = (
        export_metrics_csv(merge_with_latest(rows, target.parent / "metrics_latest.csv"), target.parent)
        if rows
        else None
    )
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
        "python -m job_automation bench all --update-docs",
        "",
        "# Run one stage offline or against local Ollama",
        "python -m job_automation bench 02-match [--live] [--save-dir /tmp/bench-out]",
        "",
        "# Compare two saved runs (current vs candidate prompt)",
        "python -m job_automation bench --compare /tmp/bench-out/a.json /tmp/bench-out/b.json",
        "",
        "# Re-draw every chart from benchmarks/*/results.json (runs no suite); extra saved runs add a comparison",
        "python -m job_automation bench charts [--runs /tmp/bench-out/a.json /tmp/bench-out/b.json]",
        "```",
        "",
        "## Reading the Charts",
        "",
        "Each suite folder holds data only (`held-out/`, `tuning/`) plus `results.json`, written by `--update-docs`:",
        "`suite`, `dataset`, `scorer_version`, `prompt_version`, `model`, `split`, one `generated_at` date,",
        "`totals` (accuracy, determinism share, calls/item, p50 ms, gate verdict) and one row per held-out case",
        "(`case_id`, `passed`, `score`, `calls`, `latency_ms`, short `reason` on failure). One script,",
        "`src/job_automation/benchmarks/charts.py`, turns those files into SVGs (same input, same bytes):",
        "",
        "- `charts/<suite>.svg`: what the suite measures in plain words; accuracy bar with the dashed pass",
        "  threshold; determinism bar (share of items decided with 0 model calls); calls/item; p50 latency;",
        "  one green (pass) or red (fail) bar per case with its id, failures first; when `--runs` gives two or",
        "  more runs of the suite, a block showing the change between runs.",
        "- `charts/overview.svg`: every suite side by side with its gate verdict.",
        "",
        "## Trends",
        "",
        "`charts/trends.svg` plots the revisions recorded in `history.csv`, one line per suite, in three panels:",
        "accuracy, calls/item and determinism share. The x-axis is the revision order and the chart shows the",
        "last 30 revisions. With no history yet it shows a placeholder. It is refreshed by `bench all --update-docs`",
        "and `bench charts`.",
        "",
        "## Live prompt sweep",
        "",
        "`bench all --live --save-dir DIR` (`--save-dir` optional) runs the four live suites",
        "(`16-extraction`, `02-match`, `03-tailor`, `04-forms`) against local Ollama, one after another.",
        "Before any suite runs, the model settings are checked;",
        "a missing setting stops the run with exit 2 (`config:model_extract_unset`, `config:model_writer_unset`,",
        "`config:model_form_unset`). Results go to `DIR`, which defaults to `app_data_root/bench-sweeps/<stamp>`.",
        "The directory must not be inside a git work tree. `--update-docs` is rejected with live runs.",
        "",
        "`live-sweep.md` has one row per suite with the columns `suite`, `prompt_version`, `model`, `accuracy`,",
        "`Δ acc` (against the offline baseline), `calls/item`, `Δ calls`, `p50 ms`, `prompt tok`, `completion tok`",
        "and `status`. Exit codes: 0 = all suites ran (gate FAIL is reported, not an error), 1 = a suite errored and",
        "the remaining suites were skipped, 2 = preflight or setup refused. The live sweep is manual and never in CI.",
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
    if csv_path is not None:
        csv_rel = csv_path.relative_to(target.parent).as_posix()
        lines.extend([
            "![All benchmark suites at a glance](charts/overview.svg)",
            "",
            *[f"- [`{s}`](charts/{s}.svg): {SUITE_TITLES.get(s, s).split(': ', 1)[-1]}" for s in STAGES],
            "",
            f"Raw metrics: [`{csv_rel}`]({csv_rel}); per-case results: `benchmarks/<suite>/results.json`.",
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
        "Every `--update-docs` run with a ticket also appends one row per suite to `history.csv` (append-only).",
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


HISTORY_COLUMNS: tuple[str, ...] = (
    "date", "ticket", "commit", "suite", "prompt_versions", "accuracy", "calls_per_item", "det_share", "p50_ms",
    "passed",
)  # fmt: skip


class HistoryError(ValueError):
    """``history.csv`` has a foreign header or cannot be read or written."""


def _history_cell(value: object) -> str:
    """Format a value exactly as ``export_metrics_csv`` (pandas) does: float repr, bool as True/False."""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, float):
        return repr(value)
    return str(value)


def _history_share(raw: str) -> str:
    text = raw.strip().lower()
    return "" if text in {"", "n/a", "na", "none"} else _history_cell(float(text))


def append_history_rows(
    rows: Sequence[tuple[str, str, float, float, str, float, bool]],
    *,
    ticket: str,
    commit: str,
    date: str,
    path: Path,
) -> int:
    """Append one line per row in a single write; the header is written only when the file is missing or empty."""
    if not rows:
        return 0
    header = ",".join(HISTORY_COLUMNS)
    try:
        with path.open("r", encoding="utf-8", newline="") as handle:
            first = handle.readline().rstrip("\r\n")
    except FileNotFoundError:
        first = ""
    except (OSError, UnicodeDecodeError) as exc:
        raise HistoryError(f"benchmark history unreadable: {path}") from exc
    if first and first != header:
        raise HistoryError(f"benchmark history has a foreign header: {path}")
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    if not first:
        writer.writerow(HISTORY_COLUMNS)
    for stage, version, accuracy, calls, share, p50, passed in rows:
        writer.writerow([
            date, ticket, commit, stage, version, _history_cell(accuracy), _history_cell(calls),
            _history_share(share), _history_cell(p50), _history_cell(passed),
        ])  # fmt: skip
    try:
        with path.open("a", encoding="utf-8", newline="") as handle:
            handle.write(buffer.getvalue())
    except OSError as exc:
        raise HistoryError(f"benchmark history not writable: {path}") from exc
    return len(rows)


def read_history_rows(path: Path) -> list[dict[str, str]]:
    """Read ``history.csv`` as dicts keyed by ``HISTORY_COLUMNS``; a missing or empty file is ``[]``."""
    try:
        with path.open("r", encoding="utf-8", newline="") as handle:
            reader = csv.reader(handle)
            first = next(reader, None)
            if first is None:
                return []
            if first != list(HISTORY_COLUMNS):
                raise HistoryError(f"benchmark history has a foreign header: {path}")
            return [dict(zip(HISTORY_COLUMNS, row, strict=False)) for row in reader if row]
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        raise HistoryError(f"benchmark history unreadable: {path}") from exc


class TicketError(ValueError):
    """The ticket id is invalid or cannot be resolved from the branch."""


class NotStageBranchError(TicketError):
    """No --ticket and the current branch is not a ``stage-*`` branch (e.g. ``main``)."""


_TICKET_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")


def _current_branch() -> str:
    try:
        out = _git("rev-parse", "--abbrev-ref", "HEAD")
    except (OSError, subprocess.SubprocessError) as exc:
        raise TicketError("cannot read the git branch; pass --ticket") from exc
    if out.returncode:
        raise TicketError("cannot read the git branch; pass --ticket")
    return out.stdout.strip()


def resolve_ticket(explicit: str | None, *, branch_reader: Callable[[], str] = _current_branch) -> str:
    """The explicit ticket, else the current ``stage-*`` branch name; both must be a safe id."""
    if explicit is not None:
        ticket = explicit
    else:
        ticket = branch_reader()
        if not ticket.startswith("stage-"):
            raise NotStageBranchError(f"branch {ticket!r} is not a stage-* branch; pass --ticket")
    if not _TICKET_RE.fullmatch(ticket):
        raise TicketError(f"invalid ticket id {ticket!r}")
    return ticket


def merge_with_latest(
    rows: Sequence[tuple[str, str, float, float, str, float, bool]], latest_csv: Path
) -> list[tuple[str, str, float, float, str, float, bool]]:
    """Fresh rows replace same-suite rows of ``metrics_latest.csv``; suites keep ``STAGES`` order."""
    merged: dict[str, tuple[str, str, float, float, str, float, bool]] = {}
    try:
        if latest_csv.is_file():
            with latest_csv.open(encoding="utf-8", newline="") as handle:
                for rec in csv.DictReader(handle):
                    merged[rec["stage"]] = (
                        rec["stage"], rec["prompt_version"], float(rec["accuracy"]), float(rec["calls_per_item"]),
                        rec["det_share"] or "n/a", float(rec["p50_ms"]), rec["passed"] == "True",
                    )  # fmt: skip
    except (OSError, KeyError, ValueError, csv.Error):
        # Design fallback: unreadable latest file -> fresh rows only, with a warning.
        print(
            f"benchmark: warning: {latest_csv} unreadable; metrics_latest.csv rebuilt from fresh rows",
            file=sys.stderr,
        )
        merged = {}
    for row in rows:
        merged[row[0]] = row
    order = {stage: n for n, stage in enumerate(STAGES)}
    return sorted(merged.values(), key=lambda row: order.get(row[0], len(order)))


def _rebuild_docs_from_results() -> None:
    """Rewrite README and CSV from every suite's results.json: runs no suite, appends no history."""
    rows = _with_stored_suites([], _ROOT / "benchmarks")
    if rows:
        update_benchmark_docs(rows)


def _render_charts(args: argparse.Namespace) -> int:
    from job_automation.benchmarks.charts import render_result_charts

    for path in render_result_charts(_ROOT / "benchmarks", tuple(args.runs)):
        print(f"Chart {path.relative_to(_ROOT).as_posix()}")
    return 0


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """Declare the ``bench`` subcommand's arguments on the single app parser."""
    parser.add_argument("stage", nargs="*", choices=("all", "charts", *STAGES), help="suite names, `all` or `charts`")
    parser.add_argument(
        "--ticket", default=None, help="ticket id for history.csv (default: the stage-* branch, else no history row)"
    )
    parser.add_argument("--runs", nargs="*", type=Path, default=(), help="`charts`: extra --save-dir result files")
    parser.add_argument("--cases", type=Path, default=None)
    parser.add_argument("--save-dir", type=Path, default=None, help="write the result JSON here (outside git)")
    parser.add_argument("--live", action="store_true", help="use local Ollama instead of recorded output")
    parser.add_argument("--update-docs", action="store_true", help="update benchmarks/README.md with current results")
    parser.add_argument("--compare", nargs=2, type=Path, metavar=("A", "B"), help="saved current vs candidate")


def _usage_error(message: str) -> SystemExit:
    print(f"benchmark: {message}", file=sys.stderr)
    return SystemExit(2)


def run_benchmarks(
    args: argparse.Namespace,
    *,
    live_settings: Callable[[], OllamaSettings] | None = None,
    live_preflight: Callable[[Any], str | None] | None = None,
) -> int:
    if args.compare:
        return _compare(*args.compare)
    names: list[str] = list(args.stage or [])
    if ("all" in names or "charts" in names) and len(names) > 1:
        raise _usage_error("`all` and `charts` cannot be combined with other suites")
    if names == ["charts"]:
        _rebuild_docs_from_results()
        return _render_charts(args)
    ticket: str | None = None
    if args.update_docs and not args.live:  # validated before any suite runs
        try:
            ticket = resolve_ticket(args.ticket, branch_reader=_current_branch)
        except NotStageBranchError:
            # Off a ticket branch (e.g. main): refresh README, CSV and charts, but record no history row.
            print("benchmark: no stage-* branch or --ticket; history.csv unchanged", file=sys.stderr)
        except TicketError as exc:
            raise _usage_error(str(exc)) from exc
    if names == ["all"] and args.live:
        if live_settings is None:
            raise SystemExit("--live needs the app settings: run it as `python -m job_automation bench`")
        return _bench_all_live(args, live_settings(), preflight=live_preflight)  # type: ignore[arg-type]
    if names and names != ["all"]:
        failed = False
        doc_rows: list[tuple[str, str, float, float, str, float, bool]] = []
        for stage in names:
            summary, passed, payload = _run(stage, args, live_settings)
            failed |= not passed
            if args.update_docs:
                _write_results(stage, payload)
                *_, acc, calls, det, _gate, _live = STAGES[stage]
                h = summary["held-out"]
                share = "n/a" if det is None else f"{h[det]:.4g}"
                doc_rows.append((stage, _prompt_version(stage), h[acc], h[calls], share, h["p50_ms"], passed))
        if args.update_docs:
            if not doc_rows:
                return 1
            update_benchmark_docs(doc_rows, live=args.live, ticket=ticket)
            _render_charts(args)
        return 1 if failed else 0
    print(f"{'stage':<12}{'accuracy':>10}{'calls/item':>12}{'det.share':>11}{'p50 ms':>9}  gate")
    failed = False
    doc_rows = []
    for stage, (*_, acc, calls, det, _gate, _live) in STAGES.items():
        args.save_dir = None
        with contextlib.redirect_stdout(io.StringIO()):
            summary, passed, payload = _run(stage, args, live_settings)
        if args.update_docs:
            _write_results(stage, payload)
        h = summary["held-out"]
        share = "n/a" if det is None else f"{h[det]:.4g}"
        verdict = "PASS" if passed else "FAIL"
        print(f"{stage:<12}{h[acc]:>10.4g}{h[calls]:>12.4g}{share:>11}{h['p50_ms']:>9.4g}  {verdict}")
        doc_rows.append((stage, _prompt_version(stage), h[acc], h[calls], share, h["p50_ms"], passed))
        failed |= not passed
    if args.update_docs:
        doc_path = update_benchmark_docs(doc_rows, live=args.live, ticket=ticket)
        print(f"Updated {doc_path}")
        _render_charts(args)
    return 1 if failed else 0
