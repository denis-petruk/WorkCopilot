"""Stage 03 tailoring benchmark: recorded fake writer responses through the real tailoring and review path.

Run: ``python -m job_automation.tailor_benchmark [--cases DIR] [--save-dir DIR]``.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import statistics
import tempfile
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from job_automation.candidate.models import Candidate
from job_automation.extraction_benchmark import CountingLLMPort
from job_automation.extraction_benchmark_evidence import _atomic_write_private_json, capture_checkout_provenance
from job_automation.infrastructure.llm.tailoring import TAILORING_VERSION, LLMTailoringWriter
from job_automation.infrastructure.storage.document_repo import FileDocumentRepository
from job_automation.jobs.models import (
    Job,
    JobAlias,
    JobDescription,
    JobLocation,
    JobPostingFacts,
    JobRequirements,
    JobRequirementsSnapshot,
    JobSourceKey,
)
from job_automation.match_benchmark import _mean
from job_automation.shared.llm import LLMRequest, LLMResult, UsageSnapshot
from job_automation.tailoring.documents import DocumentPair
from job_automation.tailoring.service import Decision, TailoringService

CASES_ROOT = Path(__file__).resolve().parents[2] / "benchmarks" / "03-tailor"
SPLITS = ("tuning", "held-out")
_UNSUPPORTED = {"unsupported_number", "unsupported_employer"}


@dataclass
class CaseResult:
    case_id: str
    calls: int
    calls_ok: bool
    handoff_ok: bool
    untouched_ok: bool
    invented: bool
    flagged: bool
    coverage: float | None
    elapsed_ms: float
    prompts: tuple[str, ...]


class _Recorded:
    """Replays recorded writer responses in order; the last one repeats."""

    def __init__(self, responses: Sequence[dict[str, Any]]) -> None:
        self.responses, self.used = list(responses), 0

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        item = self.responses[min(self.used, len(self.responses) - 1)]
        self.used += 1
        return LLMResult(
            request_id=request.request_id,
            parsed=schema.model_validate(item),
            model_name="recorded",
            usage=UsageSnapshot(calls=1, prompt_tokens=1, completion_tokens=1),
        )


def build_candidate(data: dict[str, Any]) -> Candidate:
    return Candidate.model_validate_json(json.dumps(data))


def build_job(job_id: str, spec: dict[str, Any]) -> Job:
    """A stored-shape ``Job`` with cached requirements built from plain term lists."""
    source = JobSourceKey(provider="indeed", provider_job_id=job_id)
    text = spec["description"]
    terms = [
        {"kind": "skill", "name": name, "minimum_years": None, "evidence": {"quote": name}} for name in spec["terms"]
    ]
    group = {"importance": "required", "operator": "all_of", "terms": terms, "evidence": {"quote": spec["terms"][0]}}
    requirements = JobRequirements.model_validate_json(
        json.dumps(
            {"schema_version": 1, "coverage": "requirements_found", "administrative": [], "professional": [group],
             "experience": []}
        )
    )  # fmt: skip
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return Job(
        schema_version=1, job_id=job_id, revision=1, canonical_source=source,
        aliases=(JobAlias(source=source, url=f"https://www.indeed.com/viewjob?jk={job_id}"),),
        posting=JobPostingFacts(
            title=spec["title"], company=spec["company"], remote_country_codes=(),
            location=JobLocation(country_code="CA", region="Ontario", city="Toronto"), work_mode="onsite",
        ),
        description=JobDescription(source=source, text=text, sha256=digest, sanitizer_version=1),
        requirements=JobRequirementsSnapshot(
            source=source, description_sha256=digest, sanitizer_version=1, prompt_version="bench",
            model_contract="bench", requirements=requirements,
        ),
    )  # fmt: skip


async def _run_case(case: dict[str, Any]) -> CaseResult:
    expected = case["expected"]
    candidate = build_candidate(case["candidate"])
    job = build_job(case["case_id"], case["job"])
    script = [Decision(**step) for step in case.get("review", ())]
    seen: list[DocumentPair] = []
    review_calls = 0
    handed: list[DocumentPair] = []

    async def review(pair: DocumentPair) -> Decision:
        nonlocal review_calls
        review_calls += 1
        seen.append(pair)
        return script.pop(0)

    with tempfile.TemporaryDirectory() as folder:
        repository = FileDocumentRepository(Path(folder) / "data")
        repository.set_document_review(not case.get("review_off", False))
        counting = CountingLLMPort(_Recorded(case["responses"]), record_requests=True)
        service = TailoringService(
            port=LLMTailoringWriter(counting), repository=repository, candidate=lambda: candidate
        )
        started = time.perf_counter()
        outcomes = await service.deliver([(job, case["route"])], review, handed.append)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
    final = outcomes[0].pair if outcomes else None
    untouched = True
    for step, (before, after) in enumerate(zip(seen, seen[1:], strict=False)):
        keep = "letter" if case["review"][step]["kind"] == "resume" else "resume"
        untouched &= getattr(before, keep).text == getattr(after, keep).text
    flags = set(final.resume.flags + final.letter.flags) if final else set()
    held = {k.name.casefold() for k in candidate.skills}
    wanted = {t.casefold() for t in case["job"]["terms"]} & held
    resume = final.resume.text.casefold() if final else ""
    return CaseResult(
        case_id=case["case_id"],
        calls=counting.dispatched_calls,
        calls_ok=counting.dispatched_calls == expected["calls"] and review_calls == expected["reviews"],
        handoff_ok=len(handed) == expected["handed_off"],
        untouched_ok=untouched,
        invented=expected["unsupported"],
        flagged=bool(flags & _UNSUPPORTED),
        coverage=(sum(w in resume for w in wanted) / len(wanted)) if final and wanted else None,
        elapsed_ms=elapsed_ms,
        prompts=tuple(m.content for r in counting.recorded_requests for m in r.messages),
    )


def run_benchmark(split: str, cases_dir: Path | None = None) -> list[CaseResult]:
    data = json.loads(((cases_dir or CASES_ROOT) / split / "cases-v1.json").read_text(encoding="utf-8"))
    return [asyncio.run(_run_case(case)) for case in data["cases"]]


def summarize(results: Sequence[CaseResult]) -> dict[str, float]:
    clean = [r for r in results if not r.invented and r.calls]
    invented = [r for r in results if r.invented]
    called = sum(1 for r in results if r.calls)
    return {
        "unsupported_claim_rate": _mean([float(r.flagged) for r in clean]),
        "invented_detected": _mean([float(r.flagged) for r in invented]),
        "evidence_coverage": _mean([r.coverage for r in results if r.coverage is not None]),
        "calls_per_posting": round(sum(r.calls for r in results) / len(results), 4) if results else 0.0,
        "deterministic_share": round(sum(1 for r in results if r.calls == 0) / len(results), 4) if results else 0.0,
        "p50_ms": round(statistics.median([r.elapsed_ms for r in results]), 2) if results else 0.0,
        "calls_within_budget": _mean([float(r.calls_ok and r.handoff_ok) for r in results]),
        "untouched_bytes": _mean([float(r.untouched_ok) for r in results]),
        "drafted": float(called),
    }


_ROWS = (
    ("unsupported-claim rate", "unsupported_claim_rate"),
    ("invented claims caught", "invented_detected"),
    ("evidence coverage", "evidence_coverage"),
    ("calls/posting", "calls_per_posting"),
    ("deterministic share", "deterministic_share"),
    ("p50 ms", "p50_ms"),
    ("calls+handoff in budget", "calls_within_budget"),
    ("untouched doc bytes", "untouched_bytes"),
)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m job_automation.tailor_benchmark")
    parser.add_argument("--cases", type=Path, default=None, help="cases directory (default benchmarks/03-tailor)")
    parser.add_argument("--save-dir", type=Path, default=None, help="write the result JSON here (outside git)")
    args = parser.parse_args(list(argv) if argv is not None else None)
    summary = {split: summarize(run_benchmark(split, args.cases)) for split in SPLITS}
    print(f"{'metric':<26}{'tuning':>10}{'held-out':>10}")
    for label, key in _ROWS:
        print(f"{label:<26}{summary['tuning'][key]:>10.4g}{summary['held-out'][key]:>10.4g}")
    held = summary["held-out"]
    passed = (
        held["unsupported_claim_rate"] == 0.0
        and held["invented_detected"] == 1.0
        and held["calls_within_budget"] == 1.0
        and held["untouched_bytes"] == 1.0
    )
    print("PASS" if passed else "FAIL")
    if args.save_dir is not None:
        provenance = capture_checkout_provenance()
        payload = {
            "dataset": "03-tailor-v1", "model": "recorded-fake", "prompt_version": TAILORING_VERSION,
            "commit_sha": provenance.commit_sha, "dirty": provenance.is_dirty,
            "tuning": summary["tuning"], "held_out": held,
        }  # fmt: skip
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        encoded = (json.dumps(payload, indent=2) + "\n").encode()
        _atomic_write_private_json(args.save_dir / f"tailor-{stamp}.json", encoded, allow_overwrite=False)
    return 0 if passed else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
