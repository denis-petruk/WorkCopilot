"""Stage 02 match benchmark: recorded fake responses through the real search, scoring and routing path.

Run: ``python -m job_automation bench <stage>``.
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
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from job_automation.benchmarks.facts import (
    BenchmarkCaseRecord,
    JobRequirementsLike,
    score_job_requirements_extraction,
)
from job_automation.candidate.domain.models import Candidate, Employment, Position
from job_automation.infrastructure.llm.job_inference import (
    LLMJobModelExtractor,
    chunk_jd,
    verify_sponsorship,
)
from job_automation.infrastructure.storage.job_repo import SQLiteJobRepository
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.jobs.application.service import JobSearchService
from job_automation.jobs.domain.models import (
    JobAlias,
    JobLocation,
    JobModel,
    JobPostingFacts,
    JobPreferencesPayload,
    JobSourceKey,
    ProviderPosting,
    SkillReq,
    VerifiedSponsorship,
)
from job_automation.jobs.domain.policies import CandidateBackground, match_job, route
from job_automation.jobs.domain.sites import form_site
from job_automation.jobs.ports import BoardSearchResult, LookupCoverage, SearchQuery
from job_automation.shared.llm import LLMRequest, LLMResult, UsageSnapshot
from job_automation.shared.llm_counting import CountingLLMPort
from job_automation.skills.domain.models import normalize_skill_name
from job_automation.skills.domain.resolver import owned_keys, total_experience_months
from job_automation.skills.domain.seed import build_seed_catalog

CASES_ROOT = Path(__file__).resolve().parents[3] / "benchmarks" / "02-match"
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
    final_accuracy: float | None
    elapsed_ms: float | None
    prompts: tuple[str, ...]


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


async def _run_case(case: dict[str, Any]) -> CaseResult:
    expected = case["expected"]
    supported = owned_keys(build_seed_catalog(), case.get("supported", ()))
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
                chunk=lambda text: chunk_jd(text, catalog),
                extractor=LLMJobModelExtractor(llm),
                clock=lambda: _NOW,
                evidence=lambda: (lambda q: normalize_skill_name(q.name) in supported, authorizations),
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
        run = repository.current_run(preferences.preferences_id)
        final = None
        if run is not None and results.ready:
            requirements = repository.read_ready(run, results.ready[0].job_id).requirements
            final = None if requirements is None else requirements.requirements
    jobs = len(results.ready) + len(results.unresolved)
    return CaseResult(
        case_id=case["case_id"],
        route_ok=routes == sorted(expected["routes"])
        and ("reason" not in expected or [e.reason for e in results.unresolved] == [expected["reason"]]),
        calls_ok=counting.dispatched_calls == expected["calls"],
        jobs_ok=jobs == expected["jobs"] if case.get("dedupe") else None,
        jobs=jobs,
        calls=counting.dispatched_calls,
        final_accuracy=_accuracy(reference, final),
        elapsed_ms=elapsed_ms,
        prompts=tuple(m.content for r in counting.recorded_requests for m in r.messages),
    )


def _route_case(case: dict[str, Any]) -> CaseResult:
    decided = route(case["score"], case["eligibility"])
    return CaseResult(case["case_id"], [decided] == case["expected"]["routes"], True, None, 0, 0, None, None, ())


def _form_site_case(case: dict[str, Any]) -> CaseResult:
    actual = form_site(case["form_site_url"]).label()
    return CaseResult(case["case_id"], actual == case["expected"]["site"], True, None, 0, 0, None, None, ())


def _match_job_case(case: dict[str, Any]) -> CaseResult:
    spec = case["match_job"]
    expected = case["expected"]
    positions = [
        Position(
            position_id=f"pos-{idx}",
            title=span.get("title", "Developer"),
            start_date=span["start_date"],
            end_date=span.get("end_date"),
            is_current=bool(span.get("is_current", False)),
        )
        for idx, span in enumerate(spec.get("spans", ()))
    ]
    candidate = Candidate(
        candidate_id=f"cand-{case['case_id']}",
        employment=[Employment(employment_id="emp-0", company="Example Co", positions=positions)] if positions else [],
    )
    ref_date = date.fromisoformat(spec.get("reference_date", "2026-01-05"))
    total_months = total_experience_months(candidate, reference_date=ref_date)
    background = CandidateBackground(total_months=total_months, education=())
    supported = owned_keys(build_seed_catalog(), spec.get("supported", ()))
    authorizations = [_Authorization(**item) for item in spec.get("authorizations", ())]
    raw_sponsorship = spec.get("raw_sponsorship")
    sponsorship: VerifiedSponsorship = (
        verify_sponsorship(raw_sponsorship, spec.get("jd_text", ""))
        if raw_sponsorship is not None
        else spec.get("sponsorship", "")
    )
    model = JobModel(
        countries=tuple(spec.get("countries", ())),
        sponsorship=sponsorship,
        clearance_required=bool(spec.get("clearance_required", False)),
        min_years=spec.get("min_years"),
        required_skills=tuple(SkillReq(**s) for s in spec.get("required_skills", ())),
        preferred_skills=tuple(spec.get("preferred_skills", ())),
        requirements=tuple(spec.get("requirements", ())),
    )
    res = match_job(model, (lambda q: normalize_skill_name(q.name) in supported, authorizations), background)
    route_ok = (
        res.route == expected["route"]
        and res.reason == expected.get("reason")
        and (not expected.get("detail_non_empty") or bool(res.detail))
        and (expected.get("sponsorship") is None or model.sponsorship == expected["sponsorship"])
    )
    return CaseResult(case["case_id"], route_ok, True, None, 0, 0, None, None, ())


def _run_dispatch(case: dict[str, Any]) -> CaseResult:
    if "score" in case:
        return _route_case(case)
    if "form_site_url" in case:
        return _form_site_case(case)
    if "match_job" in case:
        return _match_job_case(case)
    return asyncio.run(_run_case(case))


def run_benchmark(split: str, cases_dir: Path | None = None) -> list[CaseResult]:
    data = json.loads(((cases_dir or CASES_ROOT) / split / "cases-v1.json").read_text(encoding="utf-8"))
    return [_run_dispatch(case) for case in data["cases"]]


def mean(values: list[float]) -> float:
    return round(sum(values) / len(values), 4) if values else 0.0


def summarize(results: Sequence[CaseResult]) -> dict[str, float]:
    piped = [r for r in results if r.elapsed_ms is not None]
    jobs = sum(r.jobs for r in piped)
    return {
        "dedupe_accuracy": mean([float(r.jobs_ok) for r in results if r.jobs_ok is not None]),
        "facts_final": mean([r.final_accuracy for r in results if r.final_accuracy is not None]),
        "route_accuracy": mean([float(r.route_ok) for r in results]),
        "calls_per_posting": round(sum(r.calls for r in piped) / jobs, 4) if jobs else 0.0,
        "deterministic_share": round(sum(r.jobs for r in piped if r.calls == 0) / jobs, 4) if jobs else 0.0,
        "p50_ms": round(statistics.median([r.elapsed_ms or 0.0 for r in piped]), 2) if piped else 0.0,
        "calls_within_budget": mean([float(r.calls_ok) for r in results]),
    }


_ROWS = (
    ("dedupe accuracy", "dedupe_accuracy"),
    ("facts final", "facts_final"),
    ("route accuracy", "route_accuracy"),
    ("calls/posting", "calls_per_posting"),
    ("deterministic share", "deterministic_share"),
    ("p50 ms", "p50_ms"),
    ("calls within budget", "calls_within_budget"),
)
