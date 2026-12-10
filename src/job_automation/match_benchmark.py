"""Stage 02 match benchmark: recorded fake responses through the real search, scoring and routing path.

Run: ``python -m job_automation.bench <stage>``.
"""

from __future__ import annotations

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

from pydantic import BaseModel, ValidationError

from job_automation.bench import stage_main
from job_automation.extraction_benchmark import CountingLLMPort, aggregate_phase_stats
from job_automation.extraction_benchmark_evidence import (
    ComparisonResultRecord,
)
from job_automation.extraction_benchmark_facts import (
    BenchmarkCaseRecord,
    JobRequirementsLike,
    score_job_requirements_extraction,
)
from job_automation.infrastructure.llm.job_inference import (
    _FULL_TEXT_CHARS,
    JobRequirementsDTO,
    LLMJobRequirementsExtractor,
    _draft,
    _heading,
    _number_lines,
    _select,
)
from job_automation.infrastructure.storage.job_repo import SQLiteJobRepository
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.jobs.contracts import BoardSearchResult, LookupCoverage, SearchQuery
from job_automation.jobs.models import (
    JobAlias,
    JobLocation,
    JobPostingFacts,
    JobPreferencesPayload,
    JobSourceKey,
    ProviderPosting,
)
from job_automation.jobs.policies import route
from job_automation.jobs.service import JobSearchService
from job_automation.shared.llm import LLMRequest, LLMResult, UsageSnapshot

CASES_ROOT = Path(__file__).resolve().parents[2] / "benchmarks" / "02-match"
SPLITS = ("tuning", "held-out")
_NOW = datetime(2026, 1, 5, 12, tzinfo=UTC)


@dataclass
class CaseResult:
    case_id: str
    route_ok: bool
    calls_ok: bool
    jobs_ok: bool | None
    jobs: int
    calls: int
    first_accuracy: float | None
    final_accuracy: float | None
    elapsed_ms: float | None
    prompts: tuple[str, ...]
    fallback: bool | None = None
    partial: bool = False
    draft_accuracy: float | None = None


@dataclass
class _Authorization:
    country_code: str
    authorized: bool
    requires_sponsorship: bool | None = None


class Recorded:
    """Replays recorded model responses in order for every benchmark; the last one repeats (none: no answers)."""

    def __init__(self, responses: Sequence[dict[str, Any]]) -> None:
        self.responses, self.used = list(responses), 0

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        item = self.responses[min(self.used, len(self.responses) - 1)] if self.responses else {"answers": []}
        self.used += 1
        return LLMResult(
            request_id=request.request_id, parsed=schema.model_validate(item), model_name="recorded",
            usage=UsageSnapshot(calls=1, prompt_tokens=1, completion_tokens=1),
        )  # fmt: skip


class _Search:
    def __init__(self, postings: tuple[ProviderPosting, ...]) -> None:
        self.postings = postings

    async def search(self, query: SearchQuery) -> BoardSearchResult:
        return BoardSearchResult(
            postings=self.postings,
            coverage=tuple(
                LookupCoverage(query_ordinal=query.query_ordinal, provider=p, status="exhausted_supported_search")
                for p in query.providers
            ),
        )


class _Handle:
    def release(self) -> None:
        return None


class _Lease:
    async def acquire(self, timeout_s: float) -> _Handle:
        del timeout_s
        return _Handle()


def _posting(case: dict[str, Any], item: dict[str, Any]) -> ProviderPosting:
    provider_id = item["provider_id"]
    return ProviderPosting(
        alias=JobAlias(
            source=JobSourceKey(provider="indeed", provider_job_id=provider_id),
            url=f"https://www.indeed.com/viewjob?jk={provider_id}",
        ),
        facts=JobPostingFacts(
            title="Senior Python Developer",
            company="Example",
            location=JobLocation(country_code="CA", region="Ontario", city="Toronto"),
            work_mode="onsite",
            remote_country_codes=(),
            compensation=None,
        ),
        description=case["description"],
        apply_url=item.get("apply_url"),
        requisition_id=item.get("requisition_id"),
    )


def _payload(case: dict[str, Any]) -> JobPreferencesPayload:
    assumed = [{"country_code": "CA", "assumes_authorized": True}] if case.get("assume_ca") else []
    return JobPreferencesPayload.model_validate_json(
        json.dumps(
            {
            "schema_version": 1,
            "targets": [{"title": "Python Developer"}],
            "scopes": [{"country_code": "CA", "work_mode": "onsite", "region": "Ontario", "city": "Toronto"}],
            "work_authorization_assumptions": assumed,
            }
        )
    )


def _reference(case: dict[str, Any]) -> BenchmarkCaseRecord | None:
    claims = case.get("reference_claims")
    if not claims:
        return None
    text = case["description"]
    record = {
        "case_id": case["case_id"],
        "kind": "job_requirements",
        "case_revision": 1,
        "source_text": text,
        "source_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "reference_claims": claims,
    }
    return BenchmarkCaseRecord.model_validate_json(json.dumps(record))


def _accuracy(reference: BenchmarkCaseRecord | None, output: JobRequirementsLike | None) -> float | None:
    if reference is None or output is None:
        return None
    return score_job_requirements_extraction(reference, output).accuracy


def _fallback(text: str) -> bool | None:
    """True when a long description has no keep/pref heading, so selection falls back to keywords only."""
    if len(text) <= _FULL_TEXT_CHARS:
        return None
    heads = (_heading(x) for x in _number_lines(text)[0])
    return not any(h and h.lastgroup != "drop" for h in heads)


async def _run_case(case: dict[str, Any]) -> CaseResult:
    expected = case["expected"]
    supported = {name.casefold() for name in case.get("supported", ())}
    catalog = tuple(case.get("catalog", case.get("supported", ())))
    authorizations = [_Authorization(**item) for item in case.get("authorizations", ())]
    warm = case.get("warm")
    postings = tuple(_posting(case, item) for item in case["postings"])
    with tempfile.TemporaryDirectory() as folder:
        db = SQLiteDatabase(Path(folder).resolve() / "application.db")
        db.apply_migrations()
        with db.transaction() as con:
            con.execute(
                "INSERT INTO candidates(candidate_id, schema_version, revision, intake_status, is_active, "
                "payload_json, created_at, updated_at) VALUES ('candidate', 2, 0, 'draft', 1, '{}', 'now', 'now')"
            )
        repository = SQLiteJobRepository(db)
        counting = CountingLLMPort(Recorded(case["responses"]), record_requests=True)

        def build(llm: CountingLLMPort, found: tuple[ProviderPosting, ...]) -> JobSearchService:
            return JobSearchService(
                repository=repository,
                search=_Search(found),
                lease=_Lease(),
                extraction=LLMJobRequirementsExtractor(llm, repair=True, skill_names=catalog),
                clock=lambda: _NOW,
                evidence=lambda: (lambda q: q.name.casefold() in supported, authorizations),
            )

        # "warm": a first run (the same postings, or the listed earlier ones) fills the cache and identity store.
        earlier = tuple(_posting(case, item) for item in warm) if isinstance(warm, list) else postings
        service = build(counting, earlier if warm else postings)
        preferences = service.create_preferences(_payload(case))
        if warm:
            await service.search_jobs(preferences.preferences_id, 1)
            counting = CountingLLMPort(Recorded(case["responses"]), record_requests=True)
            service = build(counting, postings)
        started = time.perf_counter()
        await service.search_jobs(preferences.preferences_id, 1)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        results = service.list_results(preferences.preferences_id)
        routes = sorted([e.route or "skip" for e in results.ready] + ["skip" for _ in results.unresolved])
        reference = _reference(case)
        with db.transaction(write=False) as con:
            partial = con.execute("SELECT 1 FROM jobs WHERE requirements_json LIKE '%|partial%'").fetchone() is not None
        run = repository.current_run(preferences.preferences_id)
        final = None
        if run is not None and results.ready:
            requirements = repository.read_ready(run, results.ready[0].job_id).requirements
            final = None if requirements is None else requirements.requirements
    jobs, first = len(results.ready) + len(results.unresolved), counting.first_parsed
    lines, _ = _number_lines(case["description"])
    return CaseResult(
        case_id=case["case_id"],
        route_ok=routes == sorted(expected["routes"]),
        calls_ok=counting.dispatched_calls == expected["calls"],
        jobs_ok=jobs == expected["jobs"] if case.get("dedupe") else None,
        jobs=jobs,
        calls=counting.dispatched_calls,
        first_accuracy=_accuracy(reference, first if isinstance(first, JobRequirementsDTO) else None),
        final_accuracy=_accuracy(reference, final),
        elapsed_ms=elapsed_ms,
        prompts=tuple(m.content for r in counting.recorded_requests for m in r.messages),
        fallback=_fallback(case["description"]),
        partial=partial,
        draft_accuracy=_accuracy(reference, _draft(_select(lines, case["description"], catalog), catalog)),
    )


def _route_case(case: dict[str, Any]) -> CaseResult:
    decided = route(case["score"], case["eligibility"])
    return CaseResult(case["case_id"], [decided] == case["expected"]["routes"], True, None, 0, 0, None, None, None, ())


def run_benchmark(split: str, cases_dir: Path | None = None) -> list[CaseResult]:
    data = json.loads(((cases_dir or CASES_ROOT) / split / "cases-v1.json").read_text(encoding="utf-8"))
    return [
        _route_case(case) if "score" in case else asyncio.run(_run_case(case)) for case in data["cases"]
    ]


def _mean(values: list[float]) -> float:
    return round(sum(values) / len(values), 4) if values else 0.0


def summarize(results: Sequence[CaseResult]) -> dict[str, float]:
    piped = [r for r in results if r.elapsed_ms is not None]
    jobs = sum(r.jobs for r in piped)
    return {
        "dedupe_accuracy": _mean([float(r.jobs_ok) for r in results if r.jobs_ok is not None]),
        "facts_first_pass": _mean([r.first_accuracy for r in results if r.first_accuracy is not None]),
        "facts_final": _mean([r.final_accuracy for r in results if r.final_accuracy is not None]),
        "route_accuracy": _mean([float(r.route_ok) for r in results]),
        "calls_per_posting": round(sum(r.calls for r in piped) / jobs, 4) if jobs else 0.0,
        "deterministic_share": round(sum(r.jobs for r in piped if r.calls == 0) / jobs, 4) if jobs else 0.0,
        "p50_ms": round(statistics.median([r.elapsed_ms or 0.0 for r in piped]), 2) if piped else 0.0,
        "calls_within_budget": _mean([float(r.calls_ok) for r in results]),
        "fallback_share": _mean([float(r.fallback) for r in results if r.fallback is not None]),
        "partial_count": float(sum(r.partial for r in results)),
        "draft_accuracy": _mean([r.draft_accuracy for r in results if r.draft_accuracy is not None]),
    }


def _baseline(path: Path | None) -> dict[str, float] | None:
    """Stage 01 requirements-extraction numbers from a saved comparison record, else None."""
    if path is None:
        return None
    try:
        record = ComparisonResultRecord.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValidationError):
        return None
    items = [m for m in record.measurements if m.arm_id == "arm_1" and m.case_kind == "job_requirements"]
    if not items:
        return None
    return {
        "facts_final": aggregate_phase_stats(items, "final_result").mean_accuracy or 0.0,
        "calls_per_posting": _mean([float(m.dispatched_calls) for m in items]),
        "p50_ms": round(statistics.median(m.total_elapsed_ms for m in items), 2),
    }


_ROWS = (
    ("dedupe accuracy", "dedupe_accuracy"),
    ("facts first-pass", "facts_first_pass"),
    ("facts final", "facts_final"),
    ("route accuracy", "route_accuracy"),
    ("calls/posting", "calls_per_posting"),
    ("deterministic share", "deterministic_share"),
    ("p50 ms", "p50_ms"),
    ("calls within budget", "calls_within_budget"),
    ("fallback share", "fallback_share"),
    ("partial count", "partial_count"),
    ("draft accuracy", "draft_accuracy"),
)


main = stage_main("02-match")

