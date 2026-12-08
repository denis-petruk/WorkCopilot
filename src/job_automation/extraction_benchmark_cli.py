"""Terminal CLI for Stage 01 blind A/B extraction baseline comparison."""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import re
import secrets
import shutil
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, TextIO

from job_automation.bootstrap import build_extraction_benchmark_executors
from job_automation.config import AppSettings, ConfigurationError
from job_automation.extraction_benchmark import (
    BENCHMARK_WORKFLOW_ID,
    JOB_VALIDATOR_ID,
    RESUME_VALIDATOR_ID,
    BenchmarkSetupError,
    CaseArmMeasurement,
    aggregate_phase_stats,
    build_arm_settings_snapshot,
    canonical_schema_sha256,
    load_packaged_bundle,
    run_case_for_arm,
)
from job_automation.extraction_benchmark_evidence import (
    BenchmarkPersistenceError,
    BenchmarkProvenanceError,
    BenchmarkSecurityError,
    BlindCaseAssignment,
    ComparisonResultRecord,
    HumanRatingChoice,
    capture_checkout_provenance,
    compute_result_cache_key,
    default_evidence_directory,
    default_result_cache_directory,
    lookup_cached_arm_result,
    publish_comparison_result,
    store_cached_arm_result,
    validate_evidence_directory,
    validate_loopback_ollama_host,
    verify_provenance_unchanged,
)
from job_automation.extraction_benchmark_facts import SCORER_VERSION, BenchmarkCaseRecord
from job_automation.infrastructure.llm.job_inference import (
    JOB_REQUIREMENTS_VERSION,
    JobRequirementsDTO,
)
from job_automation.infrastructure.llm.resume_parser import (
    RESUME_EXTRACTION_VERSION,
    ResumeExtraction,
)
from job_automation.shared.llm import LLMPort

ArmId = Literal["arm_1", "arm_2"]
ArmPortFactory = Callable[[AppSettings, ArmId], LLMPort]

_ANSI_CSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_ANSI_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")

_RATING_MAP: dict[str, HumanRatingChoice] = {
    "1": "A better",
    "a": "A better",
    "a better": "A better",
    "2": "B better",
    "b": "B better",
    "b better": "B better",
    "3": "tie",
    "t": "tie",
    "tie": "tie",
    "4": "both unacceptable",
    "u": "both unacceptable",
    "both unacceptable": "both unacceptable",
}


@dataclass(frozen=True, slots=True)
class ComparisonSessionResult:
    exit_code: int
    saved_path: Path | None
    record: ComparisonResultRecord | None
    error_code: str | None = None


def sanitize_terminal_text(text: str) -> str:
    """Strip ANSI escape sequences and C0/C1 control characters while preserving newlines."""
    cleaned = _ANSI_OSC_RE.sub("", text)
    cleaned = _ANSI_CSI_RE.sub("", cleaned)
    cleaned = cleaned.replace("\t", "    ")
    cleaned = _CONTROL_CHARS_RE.sub("", cleaned)
    return cleaned


def _arm_distinctness_tuple(settings: AppSettings) -> tuple[object, ...]:
    return (
        settings.model_extract.strip(),
        settings.ollama_reasoning,
        settings.ollama_temperature,
        settings.llm_num_ctx,
        settings.ollama_num_predict,
        settings.job_extraction_max_tokens,
    )


def _format_blind_projection(measurement: CaseArmMeasurement) -> str:
    projection = measurement.final_result.safe_output_projection
    if projection is None:
        return "Output unavailable"
    return sanitize_terminal_text(json.dumps(projection, indent=2, ensure_ascii=False))


def _wrap_lines(text: str, width: int) -> list[str]:
    safe_width = max(20, width)
    lines: list[str] = []
    for raw_line in text.splitlines() or [""]:
        if len(raw_line) <= safe_width:
            lines.append(raw_line)
        else:
            start = 0
            while start < len(raw_line):
                lines.append(raw_line[start : start + safe_width])
                start += safe_width
    return lines


def _render_blind_case(
    *,
    index: int,
    total: int,
    source_text: str,
    output_a: str,
    output_b: str,
    width: int,
) -> str:
    safe_source = sanitize_terminal_text(source_text)
    header = f"=== Case {index}/{total} ==="
    if width >= 110:
        col_w = max(32, (width - 6) // 3)
        src_lines = _wrap_lines(safe_source, col_w)
        a_lines = _wrap_lines(output_a, col_w)
        b_lines = _wrap_lines(output_b, col_w)
        max_len = max(len(src_lines), len(a_lines), len(b_lines))
        rows = [
            header,
            f"{'SOURCE':<{col_w}} | {'OUTPUT A':<{col_w}} | {'OUTPUT B':<{col_w}}",
            f"{'-' * col_w}-+-{'-' * col_w}-+-{'-' * col_w}",
        ]
        for i in range(max_len):
            s = src_lines[i] if i < len(src_lines) else ""
            a = a_lines[i] if i < len(a_lines) else ""
            b = b_lines[i] if i < len(b_lines) else ""
            rows.append(f"{s:<{col_w}} | {a:<{col_w}} | {b:<{col_w}}")
        return "\n".join(rows)
    return "\n".join(
        [
            header,
            "[SOURCE]",
            safe_source,
            "[OUTPUT A]",
            output_a,
            "[OUTPUT B]",
            output_b,
        ]
    )


def _prompt_rating(
    *,
    input_fn: Callable[[str], str],
    out: TextIO,
) -> HumanRatingChoice:
    prompt = "Rate outputs [1=A better, 2=B better, 3=tie, 4=both unacceptable]: "
    while True:
        raw = input_fn(prompt).strip().casefold()
        choice = _RATING_MAP.get(raw)
        if choice is not None:
            return choice
        out.write("Invalid choice. Enter 1 (A better), 2 (B better), 3 (tie), or 4 (both unacceptable).\n")


def _render_reveal(record: ComparisonResultRecord, saved_path: Path) -> str:
    lines: list[str] = [
        "",
        "=== Comparison Reveal ===",
        f"Run ID: {record.run_id}",
        f"Dataset: {record.dataset_id} ({record.dataset_revision}, sha256={record.dataset_sha256[:12]}...)",
        f"Application Checkout: {record.application_commit_sha} (dirty={record.application_is_dirty})",
        f"Workflow / Scorer: {record.workflow_id} / {record.scorer_version}",
        f"Saved Evidence: {saved_path.name}",
        "",
        "Arm Configurations:",
    ]
    for arm_id in ("arm_1", "arm_2"):
        arm = record.arms[arm_id]
        agg_first = record.aggregates[arm_id]["first_response"]
        agg_final = record.aggregates[arm_id]["final_result"]
        lines.append(
            f"  {arm_id}: model={arm.requested_model} reasoning={arm.ollama_reasoning} "
            f"temp={arm.ollama_temperature} ctx={arm.llm_num_ctx} "
            f"resume_max_tokens={arm.resume_max_tokens} job_max_tokens={arm.job_max_tokens} "
            f"first_mean_acc={agg_first.mean_accuracy} final_mean_acc={agg_final.mean_accuracy}"
        )
    lines.append("")
    lines.append("Per-Case Results:")
    by_key = {(m.case_id, m.arm_id): m for m in record.measurements}
    for assign in record.case_assignments:
        m_a = by_key[(assign.case_id, assign.label_a_arm)]
        m_b = by_key[(assign.case_id, assign.label_b_arm)]
        lines.append(
            f"  {assign.case_id} (rev {assign.case_revision}, {assign.case_kind}): "
            f"A={assign.label_a_arm}, B={assign.label_b_arm}, rating={assign.human_rating}"
        )
        for label, m in (("A", m_a), ("B", m_b)):
            lines.append(
                f"    {label} ({m.arm_id}): prompt={m.prompt_version} schema={m.wire_schema_name} "
                f"cache={m.cache_status} calls={m.dispatched_calls} "
                f"first={m.first_response.status}({m.first_response.score.accuracy}) "
                f"final={m.final_result.status}({m.final_result.score.accuracy}) "
                f"elapsed_ms={m.total_elapsed_ms:.1f}"
            )
    return "\n".join(lines) + "\n"


def _case_metadata_for_cache(case: BenchmarkCaseRecord) -> tuple[str, str, str]:
    if case.kind == "resume":
        return (
            RESUME_EXTRACTION_VERSION,
            canonical_schema_sha256(ResumeExtraction),
            RESUME_VALIDATOR_ID,
        )
    return (
        JOB_REQUIREMENTS_VERSION,
        canonical_schema_sha256(JobRequirementsDTO),
        JOB_VALIDATOR_ID,
    )


def run_comparison_session(
    arm1_settings: AppSettings,
    arm2_settings: AppSettings,
    *,
    dataset_revision: str = "held-out-v1",
    save_dir: Path | None = None,
    use_result_cache: bool = False,
    arm_port_factory: ArmPortFactory | None = None,
    input_fn: Callable[[str], str] = input,
    output_stream: TextIO | None = None,
    error_stream: TextIO | None = None,
    repo_root: Path | None = None,
    rng: random.Random | None = None,
    terminal_width: int | None = None,
    seed: int | None = None,
) -> ComparisonSessionResult:
    """Run a complete blind A/B extraction comparison session with pre-checks, rating, and save."""
    out = output_stream if output_stream is not None else sys.stdout
    err = error_stream if error_stream is not None else sys.stderr
    width = (
        terminal_width
        if terminal_width is not None
        else shutil.get_terminal_size(fallback=(100, 24)).columns
    )
    chooser: random.Random = (
        rng if rng is not None else (random.Random(seed) if seed is not None else random.SystemRandom())
    )

    # Pre-inference validation gate (0 model calls on any failure)
    try:
        if _arm_distinctness_tuple(arm1_settings) == _arm_distinctness_tuple(arm2_settings):
            raise BenchmarkSetupError("benchmark:identical_arm_settings")
        validate_loopback_ollama_host(arm1_settings.ollama_host)
        validate_loopback_ollama_host(arm2_settings.ollama_host)
        target_dir = validate_evidence_directory(
            save_dir if save_dir is not None else default_evidence_directory(arm1_settings.app_data_root)
        )
        cache_dir: Path | None = None
        if use_result_cache:
            cache_dir = validate_evidence_directory(
                default_result_cache_directory(arm1_settings.app_data_root)
            )
        loaded_bundle = load_packaged_bundle(dataset_revision, required_split="held_out")
        initial_provenance = capture_checkout_provenance(repo_root)
    except (
        BenchmarkSetupError,
        BenchmarkSecurityError,
        BenchmarkProvenanceError,
        BenchmarkPersistenceError,
        ConfigurationError,
    ) as exc:
        err.write(f"benchmark_error: {exc}\n")
        return ComparisonSessionResult(exit_code=1, saved_path=None, record=None, error_code=str(exc))

    arm_settings_map: dict[ArmId, AppSettings] = {
        "arm_1": arm1_settings,
        "arm_2": arm2_settings,
    }
    cases = loaded_bundle.bundle.cases
    total_cases = len(cases)
    planned_orders: list[tuple[tuple[ArmId, ArmId], tuple[ArmId, ArmId]]] = []
    for _ in cases:
        label_pair: tuple[ArmId, ArmId] = (
            ("arm_1", "arm_2") if chooser.random() < 0.5 else ("arm_2", "arm_1")
        )
        exec_pair: tuple[ArmId, ArmId] = (
            ("arm_1", "arm_2") if chooser.random() < 0.5 else ("arm_2", "arm_1")
        )
        planned_orders.append((label_pair, exec_pair))

    measurements_by_case: dict[tuple[str, ArmId], CaseArmMeasurement] = {}
    all_measurements: list[CaseArmMeasurement] = []
    returned_models_by_arm: dict[ArmId, list[str]] = {"arm_1": [], "arm_2": []}
    pending_cache: list[tuple[str, CaseArmMeasurement]] = []

    # Sequential execution with neutral progress only
    for idx, (case, (_label_pair, exec_pair)) in enumerate(zip(cases, planned_orders, strict=True), start=1):
        out.write(f"Running case {idx}/{total_cases}...\n")
        for arm_id in exec_pair:
            arm_cfg = arm_settings_map[arm_id]
            cached_hit: CaseArmMeasurement | None = None
            cache_key: str | None = None
            if use_result_cache and cache_dir is not None and not initial_provenance.is_dirty:
                p_ver, w_sha, v_id = _case_metadata_for_cache(case)
                cache_key = compute_result_cache_key(
                    case,
                    build_arm_settings_snapshot(arm_id, arm_cfg),
                    application_commit_sha=initial_provenance.commit_sha,
                    prompt_version=p_ver,
                    wire_schema_sha256=w_sha,
                    validator_id=v_id,
                )
                try:
                    cached_hit = lookup_cached_arm_result(
                        cache_dir, cache_key, provenance=initial_provenance
                    )
                except (BenchmarkSecurityError, BenchmarkPersistenceError, OSError):
                    cached_hit = None
                    cache_key = None
                    cache_dir = None
                    pending_cache.clear()
            injected_port = arm_port_factory(arm_cfg, arm_id) if arm_port_factory is not None else None
            executors = build_extraction_benchmark_executors(arm_cfg, llm_port=injected_port)
            measurement = asyncio.run(
                run_case_for_arm(
                    case,
                    arm_id=arm_id,
                    resume_parser=executors.resume_parser,
                    job_extractor=executors.job_extractor,
                    observer=executors.observer,
                    cached_measurement=cached_hit,
                )
            )
            if cached_hit is None:
                measurement = measurement.model_copy(update={"trace_event_count": len(executors.trace_events)})
            if (
                use_result_cache
                and cache_dir is not None
                and cache_key is not None
                and cached_hit is None
                and not initial_provenance.is_dirty
            ):
                pending_cache.append((cache_key, measurement))
            for attempt in measurement.attempts:
                if attempt.returned_model:
                    returned_models_by_arm[arm_id].append(attempt.returned_model)
            measurements_by_case[(case.case_id, arm_id)] = measurement
            all_measurements.append(measurement)

    # Blind rating phase (all cases rated before ANY reveal or file save)
    assignments: list[BlindCaseAssignment] = []
    try:
        for idx, (case, (label_pair, exec_pair)) in enumerate(
            zip(cases, planned_orders, strict=True), start=1
        ):
            label_a_arm, label_b_arm = label_pair
            out_a = _format_blind_projection(measurements_by_case[(case.case_id, label_a_arm)])
            out_b = _format_blind_projection(measurements_by_case[(case.case_id, label_b_arm)])
            panel = _render_blind_case(
                index=idx,
                total=total_cases,
                source_text=case.source_text,
                output_a=out_a,
                output_b=out_b,
                width=width,
            )
            out.write(panel + "\n")
            rating = _prompt_rating(input_fn=input_fn, out=out)
            assignments.append(
                BlindCaseAssignment(
                    case_id=case.case_id,
                    case_revision=case.case_revision,
                    case_kind=case.kind,
                    source_sha256=case.source_sha256,
                    label_a_arm=label_a_arm,
                    label_b_arm=label_b_arm,
                    execution_order=exec_pair,
                    human_rating=rating,
                )
            )
    except (EOFError, KeyboardInterrupt):
        err.write("benchmark_aborted: unrated_session_discarded\n")
        return ComparisonSessionResult(
            exit_code=130,
            saved_path=None,
            record=None,
            error_code="benchmark:aborted",
        )

    # Post-rating provenance drift verification
    try:
        verify_provenance_unchanged(initial_provenance, repo_root)
    except BenchmarkProvenanceError as exc:
        err.write(f"benchmark_error: {exc}\n")
        return ComparisonSessionResult(exit_code=1, saved_path=None, record=None, error_code=str(exc))

    arm1_measurements = tuple(m for m in all_measurements if m.arm_id == "arm_1")
    arm2_measurements = tuple(m for m in all_measurements if m.arm_id == "arm_2")
    run_id = f"bench_{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}_{secrets.token_hex(4)}"
    record = ComparisonResultRecord(
        run_id=run_id,
        created_at_utc=datetime.now(UTC),
        dataset_id=loaded_bundle.bundle.dataset_id,
        dataset_revision=loaded_bundle.bundle.dataset_revision,
        dataset_sha256=loaded_bundle.bundle_sha256,
        application_commit_sha=initial_provenance.commit_sha,
        application_is_dirty=initial_provenance.is_dirty,
        workflow_id=BENCHMARK_WORKFLOW_ID,
        resume_validator_id=RESUME_VALIDATOR_ID,
        job_validator_id=JOB_VALIDATOR_ID,
        scorer_version=SCORER_VERSION,
        arms={
            "arm_1": build_arm_settings_snapshot(
                "arm_1", arm1_settings, returned_models=returned_models_by_arm["arm_1"]
            ),
            "arm_2": build_arm_settings_snapshot(
                "arm_2", arm2_settings, returned_models=returned_models_by_arm["arm_2"]
            ),
        },
        case_assignments=tuple(assignments),
        measurements=tuple(all_measurements),
        aggregates={
            "arm_1": {
                "first_response": aggregate_phase_stats(arm1_measurements, "first_response"),
                "final_result": aggregate_phase_stats(arm1_measurements, "final_result"),
            },
            "arm_2": {
                "first_response": aggregate_phase_stats(arm2_measurements, "first_response"),
                "final_result": aggregate_phase_stats(arm2_measurements, "final_result"),
            },
        },
    )

    # Atomic save with selective write-retry loop (0 duplicate LLM calls)
    saved_path: Path | None = None
    current_dir = target_dir
    while saved_path is None:
        try:
            verify_provenance_unchanged(initial_provenance, repo_root)
        except BenchmarkProvenanceError as exc:
            err.write(f"benchmark_error: {exc}\n")
            return ComparisonSessionResult(exit_code=1, saved_path=None, record=None, error_code=str(exc))
        try:
            saved_path = publish_comparison_result(record, current_dir)
        except (BenchmarkPersistenceError, BenchmarkSecurityError, OSError) as exc:
            safe_code = (
                str(exc)
                if isinstance(exc, (BenchmarkPersistenceError, BenchmarkSecurityError))
                else "benchmark:io_error"
            )
            err.write(f"save_error: {safe_code}\n")
            try:
                answer = input_fn("Save failed. Retry save? [y/N]: ").strip().casefold()
            except (EOFError, KeyboardInterrupt):
                err.write("benchmark_aborted: save_not_completed\n")
                return ComparisonSessionResult(
                    exit_code=1, saved_path=None, record=None, error_code=safe_code
                )
            if answer not in {"y", "yes"}:
                return ComparisonSessionResult(
                    exit_code=1, saved_path=None, record=None, error_code=safe_code
                )
            try:
                alt_dir = input_fn("Alternate directory (leave blank to retry same directory): ").strip()
            except (EOFError, KeyboardInterrupt):
                return ComparisonSessionResult(
                    exit_code=1, saved_path=None, record=None, error_code=safe_code
                )
            if alt_dir:
                current_dir = Path(alt_dir)

    if cache_dir is not None:
        for cache_key, measurement in pending_cache:
            try:
                verify_provenance_unchanged(initial_provenance, repo_root)
                store_cached_arm_result(cache_dir, cache_key, measurement, provenance=initial_provenance)
            except (BenchmarkProvenanceError, BenchmarkPersistenceError, BenchmarkSecurityError, OSError):
                err.write("benchmark_warning: cache_not_saved\n")
                break

    out.write(_render_reveal(record, saved_path))
    return ComparisonSessionResult(exit_code=0, saved_path=saved_path, record=record)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m job_automation.extraction_benchmark_cli",
        description="Stage 01 blind A/B extraction baseline comparison CLI.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    cmp_parser = sub.add_parser("compare", help="Run a blind A/B comparison on held-out synthetic cases.")
    cmp_parser.add_argument("--model", type=str, default=None)
    cmp_parser.add_argument("--reasoning", action=argparse.BooleanOptionalAction, default=False)
    cmp_parser.add_argument("--temperature", type=float, default=None)
    cmp_parser.add_argument("--num-ctx", type=int, default=None)
    cmp_parser.add_argument("--resume-max-tokens", type=int, default=None)
    cmp_parser.add_argument("--job-max-tokens", type=int, default=None)
    cmp_parser.add_argument("--ollama-host", type=str, default=None)
    cmp_parser.add_argument("--data-root", type=Path, default=None)

    cmp_parser.add_argument("--alternate-model", type=str, default=None)
    cmp_parser.add_argument("--alternate-reasoning", action=argparse.BooleanOptionalAction, default=None)
    cmp_parser.add_argument("--alternate-temperature", type=float, default=None)
    cmp_parser.add_argument("--alternate-num-ctx", type=int, default=None)
    cmp_parser.add_argument("--alternate-resume-max-tokens", type=int, default=None)
    cmp_parser.add_argument("--alternate-job-max-tokens", type=int, default=None)

    cmp_parser.add_argument("--dataset-revision", type=str, default="held-out-v1")
    cmp_parser.add_argument("--save-dir", type=Path, default=None)
    cmp_parser.add_argument("--use-result-cache", action="store_true", default=False)
    cmp_parser.add_argument(
        "--seed", type=int, default=None, help="Seed assignment and execution order only; not model inference."
    )
    return parser


def _build_arm_settings(args: argparse.Namespace) -> tuple[AppSettings, AppSettings]:
    base_kwargs: dict[str, object] = {}
    if args.data_root is not None:
        base_kwargs["app_data_root"] = args.data_root
    if args.ollama_host is not None:
        base_kwargs["ollama_host"] = args.ollama_host
    base = AppSettings(**base_kwargs)

    arm1_updates: dict[str, object] = {"ollama_reasoning": bool(args.reasoning)}
    if args.model is not None:
        arm1_updates["model_extract"] = args.model
    if args.temperature is not None:
        arm1_updates["ollama_temperature"] = args.temperature
    if args.num_ctx is not None:
        arm1_updates["llm_num_ctx"] = args.num_ctx
    if args.resume_max_tokens is not None:
        arm1_updates["ollama_num_predict"] = args.resume_max_tokens
    if args.job_max_tokens is not None:
        arm1_updates["job_extraction_max_tokens"] = args.job_max_tokens
    arm1 = AppSettings(**{**base.model_dump(), **arm1_updates})

    arm2_updates: dict[str, object] = {
        "ollama_reasoning": (
            bool(args.alternate_reasoning)
            if args.alternate_reasoning is not None
            else arm1.ollama_reasoning
        )
    }
    if args.alternate_model is not None:
        arm2_updates["model_extract"] = args.alternate_model
    if args.alternate_temperature is not None:
        arm2_updates["ollama_temperature"] = args.alternate_temperature
    if args.alternate_num_ctx is not None:
        arm2_updates["llm_num_ctx"] = args.alternate_num_ctx
    if args.alternate_resume_max_tokens is not None:
        arm2_updates["ollama_num_predict"] = args.alternate_resume_max_tokens
    if args.alternate_job_max_tokens is not None:
        arm2_updates["job_extraction_max_tokens"] = args.alternate_job_max_tokens
    arm2 = AppSettings(**{**arm1.model_dump(), **arm2_updates})
    return arm1, arm2


def main(
    argv: Sequence[str] | None = None,
    *,
    arm_port_factory: ArmPortFactory | None = None,
    input_fn: Callable[[str], str] = input,
    output_stream: TextIO | None = None,
    error_stream: TextIO | None = None,
    repo_root: Path | None = None,
    rng: random.Random | None = None,
    terminal_width: int | None = None,
) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    err = error_stream if error_stream is not None else sys.stderr
    try:
        arm1, arm2 = _build_arm_settings(args)
    except ConfigurationError as exc:
        err.write(f"benchmark_error: {exc}\n")
        return 1
    result = run_comparison_session(
        arm1,
        arm2,
        dataset_revision=args.dataset_revision,
        save_dir=args.save_dir,
        use_result_cache=bool(args.use_result_cache),
        arm_port_factory=arm_port_factory,
        input_fn=input_fn,
        output_stream=output_stream,
        error_stream=error_stream,
        repo_root=repo_root,
        rng=rng,
        terminal_width=terminal_width,
        seed=args.seed,
    )
    return result.exit_code


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
