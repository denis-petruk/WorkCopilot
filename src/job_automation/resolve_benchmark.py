"""Stage 05 benchmark: synthetic parked postings through the real resolution service with recorded model output.

Run: ``python -m job_automation.resolve_benchmark [--cases DIR]``. Offline; no browser, mail or live model.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import tempfile
import time
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from job_automation.candidate.models import ApplicationProfile
from job_automation.extraction_benchmark import CountingLLMPort
from job_automation.form_benchmark import CASES_ROOT as FORM_CASES
from job_automation.form_benchmark import HtmlPage, Recorded, make_pair
from job_automation.forms.page import PagePort
from job_automation.forms.service import FormService
from job_automation.forms.submit import SubmissionGate
from job_automation.infrastructure.llm.form_answers import LLMFormAnswerer
from job_automation.infrastructure.llm.recommend import LLMRecommender
from job_automation.infrastructure.storage.form_repo import FileFormRepository
from job_automation.match_benchmark import _mean
from job_automation.resolve.service import (
    Parked,
    PoolJob,
    Question,
    RecommendAnswer,
    RecommendRequest,
    ResolveService,
)
from job_automation.tailor_benchmark import build_candidate, build_job

CASES_ROOT = Path(__file__).resolve().parents[2] / "benchmarks" / "05-resolve"
SPLITS = ("tuning", "held-out")


@dataclass
class CaseResult:
    case_id: str
    resume_ok: bool
    leaks: int
    ranking_ok: bool | None
    calls: int
    elapsed_ms: float


class _Spy:
    """Records the ranked gap request on its way to the real recommendation adapter."""

    def __init__(self, inner: LLMRecommender) -> None:
        self.inner = inner
        self.request: RecommendRequest | None = None

    async def recommend(self, request: RecommendRequest) -> RecommendAnswer:
        self.request = request
        return await self.inner.recommend(request)


async def _run_case(case: dict[str, Any], candidate_data: dict[str, Any]) -> CaseResult:
    expected = case["expected"]
    holder = {"candidate": build_candidate(candidate_data)}
    pages = {p["job_id"]: HtmlPage(p["pages"], confirms=p.get("confirms", True)) for p in case["parked"]}
    events: list[str] = []
    forms_llm = CountingLLMPort(Recorded(case.get("responses", ())))
    rec_llm = CountingLLMPort(Recorded([case.get("recommend", {"items": []})]))
    spy = _Spy(LLMRecommender(rec_llm))

    async def pause(_: str) -> bool:
        return False

    async def review(_: Any) -> Any:
        return "submit"

    def save(profile: ApplicationProfile) -> None:
        holder["candidate"] = holder["candidate"].model_copy(update={"application_profile": profile})

    def ask(question: Question) -> str:
        events.append(f"{question.scope}:{question.label}")
        answers: dict[str, str] = case["answers"]
        return answers.get(f"{question.scope}:{question.label}", answers.get(question.label, "yes"))

    @asynccontextmanager
    async def session(item: Parked) -> AsyncIterator[tuple[PagePort, str]]:
        yield pages[item.job.job_id], "resume.docx"

    with tempfile.TemporaryDirectory() as folder:
        repo = FileFormRepository(Path(folder) / "data")
        forms = FormService(
            port=LLMFormAnswerer(forms_llm), candidate=lambda: holder["candidate"], repository=repo,
            gate=SubmissionGate(repo), pause=pause, review=review, answers=repo.answer,
        )  # fmt: skip
        service = ResolveService(
            forms=forms, repository=repo, candidate=lambda: holder["candidate"], save_profile=save, port=spy
        )  # fmt: skip
        parked = []
        for p in case["parked"]:
            job = build_job(p["job_id"], {"title": p["title"], "company": p["company"], "description": "x",
                                          "terms": ["Python"]})  # fmt: skip
            repo.park(job.job_id, {"questions": p["questions"]})
            parked.append(Parked(job, make_pair(job.job_id), tuple(p["questions"]), tuple(p.get("gaps", ()))))
        pool = [PoolJob(j["job_id"], j["title"], tuple(j["gaps"])) for j in case.get("pool", ())]
        started = time.perf_counter()
        report = await service.run(
            parked, select=lambda _: set(case["select"]), ask=ask, session=session, pool=pool,
            close_countries=tuple(case.get("close_countries", ())),
        )  # fmt: skip
        elapsed_ms = (time.perf_counter() - started) * 1000.0
    values = {j: {f.id: f.value for f in (await pages[j].snapshot()).fields} for j in pages}
    leaks = sum(
        values.get(job, {}).get(field) == forbidden
        for job, bad in expected.get("forbidden", {}).items() for field, forbidden in bad.items()
    )  # fmt: skip
    resume_ok = (
        list(report.applied) == expected["applied"]
        and {k: list(v) for k, v in report.skipped.items()} == expected["skipped"]
        and events == expected["asks"]
        and all(values[j].get(f) == v for j, row in expected.get("values", {}).items() for f, v in row.items())
    )  # fmt: skip
    ranking_ok = None
    if "ranking" in expected:
        got: list[str] = [g.gap for g in spy.request.gaps] if spy.request else []
        ranking_ok = got == expected["ranking"] and [r.title for r in report.recommendations] == expected["titles"]
    return CaseResult(
        case["case_id"], resume_ok, leaks, ranking_ok, forms_llm.dispatched_calls + rec_llm.dispatched_calls, elapsed_ms
    )  # fmt: skip


def run_benchmark(split: str, cases_dir: Path | None = None) -> list[CaseResult]:
    data = json.loads(((cases_dir or CASES_ROOT) / split / "cases-v1.json").read_text(encoding="utf-8"))
    candidate = json.loads((FORM_CASES / "tuning" / "cases-v1.json").read_text(encoding="utf-8"))["candidate"]
    return [asyncio.run(_run_case(case, candidate)) for case in data["cases"]]


def summarize(results: Sequence[CaseResult]) -> dict[str, float]:
    ranked = [r for r in results if r.ranking_ok is not None]
    return {
        "resume_accuracy": _mean([float(r.resume_ok) for r in results]),
        "scope_leaks": sum(r.leaks for r in results),
        "gap_ranking": _mean([float(r.ranking_ok) for r in ranked if r.ranking_ok is not None]),
        "calls_per_run": round(sum(r.calls for r in results) / len(results), 4) if results else 0.0,
        "p50_ms": round(statistics.median([r.elapsed_ms for r in results]), 2) if results else 0.0,
    }


_ROWS = (
    ("resume-step accuracy", "resume_accuracy"), ("scope leaks", "scope_leaks"),
    ("gap ranking accuracy", "gap_ranking"), ("calls/run", "calls_per_run"), ("p50 ms", "p50_ms"),
)  # fmt: skip


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m job_automation.resolve_benchmark")
    parser.add_argument("--cases", type=Path, default=None, help="cases directory (default benchmarks/05-resolve)")
    args = parser.parse_args(list(argv) if argv is not None else None)
    summary = {split: summarize(run_benchmark(split, args.cases)) for split in SPLITS}
    print(f"{'metric':<24}{'tuning':>10}{'held-out':>10}")
    for label, key in _ROWS:
        print(f"{label:<24}{summary['tuning'][key]:>10.4g}{summary['held-out'][key]:>10.4g}")
    held = summary["held-out"]
    passed = held["scope_leaks"] == 0 and held["gap_ranking"] == 1.0 and held["resume_accuracy"] == 1.0
    print("PASS" if passed else "FAIL")
    return 0 if passed else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
