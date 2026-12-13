"""Stage 11 benchmark (``python -m job_automation bench 11-pipeline``): the bounded run loop, offline.

Real pre-check, JD locator, chunker, extractor (recorded model output), match and loop; fake board, page,
history and writer. No real browser, Ollama or network.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import statistics
import tempfile
import time
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from job_automation.benchmarks.runner import meets
from job_automation.infrastructure.browser.jd_page import locate_jd
from job_automation.infrastructure.llm.job_inference import LLMJobModelExtractor, chunk_jd, escaped
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase, SQLiteJobModelCache
from job_automation.jobs.application.pipeline import (
    FormOutcome,
    PipelinePorts,
    PrescreenProfile,
    RunReport,
    TailoredPosting,
    posting_key,
    resolve_jd,
    run_pipeline,
)
from job_automation.jobs.domain.models import Job, JobAlias, JobPostingFacts, JobSourceKey, ProviderPosting
from job_automation.jobs.domain.policies import (
    RANK_SCHEME,
    CandidateBackground,
    Qualification,
    RankScheme,
    degree_level,
)
from job_automation.jobs.ports import JobModelCache, PageRead, SearchQuery
from job_automation.shared.llm import LLMRequest, LLMResult, LLMSchemaError, UsageSnapshot
from job_automation.skills.domain.models import normalize_skill_name
from job_automation.skills.domain.resolver import owned_keys, skill_closure
from job_automation.skills.domain.seed import build_seed_catalog

CASES_ROOT = Path(__file__).resolve().parents[3] / "benchmarks" / "11-pipeline"
SPLITS = ("tuning", "held-out")
BASELINE = CASES_ROOT / "baseline.json"  # ``{"p50_ms": ...}``: a reference only, wall time differs per machine
_CATALOG = ("Python", "Django", "SQL", "Go", "AWS", "Kubernetes", "Rust", "MS SQL", "unit tests")
_QUERY = SearchQuery(query_ordinal=0, title="Developer", country_code="CA", work_mode="remote", providers=("indeed",))
_URL = "https://jobs.example.test/"


class _Recorded:
    """Replays the recorded model output for the posting whose chunks are in the request."""

    def __init__(self, outputs: dict[str, object]) -> None:
        self.outputs = outputs

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        text = request.messages[-1].content
        payload = next(out for marker, out in self.outputs.items() if marker in text)
        try:
            parsed = schema.model_validate(payload)
        except ValueError as exc:
            raise LLMSchemaError("recorded:schema") from exc
        usage = UsageSnapshot(calls=1, prompt_tokens=1, completion_tokens=1)
        return LLMResult(request_id=request.request_id, parsed=parsed, model_name="recorded", usage=usage)


def _posting(item: dict[str, Any]) -> ProviderPosting:
    return ProviderPosting(
        alias=JobAlias(
            source=JobSourceKey(provider="indeed", provider_job_id=item["id"]),
            url="https://www.indeed.com/viewjob?jk=" + item["id"],
        ),
        facts=JobPostingFacts(title="Developer", company="Example " + item["id"], remote_country_codes=()),
        description=item["description"],
        description_issue=None if item["description"] else "missing",
        apply_url=_URL + item["id"],
    )


def _key(posting: ProviderPosting) -> str:
    """The outcome key the pipeline writes for a posting (same digest as ``run_pipeline``)."""
    return hashlib.sha256(posting_key(posting).encode()).hexdigest()[:12]


def _background(candidate: dict[str, Any]) -> CandidateBackground:
    """Total years (default: the largest skill year, D14) and education of the case candidate."""
    years = candidate.get("years", max(candidate["skills"].values(), default=0))
    education = []
    for item in candidate.get("education", []):
        level = degree_level(item["credential"])
        if level is not None:
            education.append((level, bool(item["expected"])))
    return CandidateBackground(round(Decimal(str(years)) * 12), tuple(education))


async def _drive(
    case: dict[str, Any],
    cache: JobModelCache | None = None,
    scheme: RankScheme = RANK_SCHEME,
    log: list[tuple[str, Any]] | None = None,
) -> tuple[RunReport, dict[tuple[str, str], Any]]:
    def note(name: str) -> None:  # the form and record calls, only when a test asks for them (S10)
        if log is not None:
            log.append((name, None))

    async def form(job: Job, key: str) -> FormOutcome:
        note("form")
        return FormOutcome("applied")

    postings = [_posting(item) for item in case["postings"]]
    by_url = {_URL + item["id"]: item for item in case["postings"]}
    files: dict[tuple[str, str], Any] = {}
    seen = {posting_key(p) for p in postings if p.alias.source.provider_job_id in case["seen"]}

    class _Page:
        async def read(self, url: str) -> PageRead:
            page = by_url[url]["page"]
            return PageRead.model_validate(
                {**page, "final_url": page["final_url"] or url, "blocks": tuple(page["blocks"])}
            )

    recorded = {
        escaped(chunk_jd(str(await resolve_jd(p, _Page(), locate_jd)), _CATALOG).model_dump_json()): item["recorded"]
        for p, item in zip(postings, case["postings"], strict=True)
        if item["recorded"] is not None
    }
    skills, authorized = case["candidate"]["skills"], case["candidate"]["authorized"]

    async def search(query: SearchQuery) -> list[ProviderPosting]:
        return postings[query.offset : query.offset + 10]

    catalog = build_seed_catalog()

    def supported(item: Qualification) -> bool:
        target = normalize_skill_name(item.name)
        held = [Decimal(years) for name, years in skills.items() if target in skill_closure(catalog, name)]
        return bool(held) and (item.minimum_years is None or max(held) >= item.minimum_years)

    class _Auth:
        def __init__(self, code: str) -> None:
            self.country_code, self.authorized, self.requires_sponsorship = code, True, False

    async def tailor(job: Job) -> dict[str, str] | TailoredPosting:
        files = {"resume.txt": f"Synthetic résumé for {job.posting.company}", "letter.txt": "Synthetic letter"}
        if case.get("tailor_gate") == "parked":  # S10: the gate parks a hard-flagged posting (A10-R30)
            return TailoredPosting(
                files=files, resume_flags=(), letter_flags=(), gate="parked", hard=("gap_admission",), gate_calls=1
            )
        return files

    async def no_sleep(_: float) -> None:
        return None

    ports = PipelinePorts(
        rank_scheme=scheme,
        background=lambda: _background(case["candidate"]),
        run_id=case["id"],
        query=_QUERY,
        search=search,
        seen=lambda keys: {key: "skipped" for key in keys if key in seen},
        record=lambda *args: note("record"),
        applied=lambda posting: posting.alias.source.provider_job_id in case["applied"],
        jd_page=_Page(),
        locate_jd=locate_jd,
        chunk=lambda text: chunk_jd(text, _CATALOG),
        extractor=LLMJobModelExtractor(_Recorded(recorded)),
        evidence=lambda: (supported, tuple(_Auth(code) for code in authorized)),
        tailor=tailor,
        form=form if log is not None else None,
        write=lambda key, name, data: files.__setitem__((key, name), data),
        sleep=no_sleep,
        profile=(lambda: PrescreenProfile(owned_keys(catalog, skills), False, False))
        if case.get("prescreen")
        else None,
        cache=cache,
        prompt_version="bench",
    )
    return await run_pipeline(ports, max_requests=3, backoff=0.0), files


def _score(case: dict[str, Any], report: RunReport, files: dict[tuple[str, str], Any], ms: float) -> dict[str, Any]:
    got = [o.reason or ("parked" if o.gate == "parked" else "tailored") for o in report.postings]
    jd, chunks, fields = [0, 0], [0, 0], [0, 0]
    for item, outcome in zip(case["postings"], report.postings, strict=False):
        if item["page"] is not None or item["description"]:
            expected = next(e for e, o in zip(case["outcomes"], report.postings, strict=False) if o is outcome)
            if expected not in ("duplicate", "applied"):
                jd[1] += 1
                jd[0] += ((outcome.key, "jd.json") in files) == (not expected.startswith("jd_"))
        stored = files.get((outcome.key, "chunks.json"), {})
        for key, want in item["chunks"].items():
            if stored:
                chunks[1] += 1
                chunks[0] += stored[key] == "" if want == "" else want in stored[key]
        model = files.get((outcome.key, "job.json"), {})
        for key, want in item["fields"].items():
            if model:
                fields[1] += 1
                fields[0] += model.get(key) == want
    position = {_key(_posting(item)): i for i, item in enumerate(case["postings"])}
    tailored = [position.get(o.key) for o in report.postings if o.last_step in ("tailored", "form")]
    rank = tailored == [case["tailored_index"]] if "tailored_index" in case else None  # the best-ranked one
    matched = True
    for outcome in report.postings:  # the report is ordered by outcome, not by posting: pair by key
        item = case["postings"][position[outcome.key]] if outcome.key in position else {}
        for path, want in item.get("match", {}).items():
            got_value: Any = files.get((outcome.key, "match.json"), {})
            for part in path.split("."):
                got_value = got_value.get(part) if isinstance(got_value, dict) else None
            matched = matched and got_value == want
    return {
        "route": got == case["outcomes"] and report.model_calls == case.get("calls", report.model_calls)
        and rank is not False and matched,
        "rank": rank, "case_id": case["id"], "jd": jd, "chunks": chunks, "fields": fields, "ms": ms,
        "calls": report.model_calls, "postings": len(report.postings), "requests": report.jobspy_requests,
        "deterministic": sum(1 for o in report.postings if o.last_step in ("precheck", "jd")),
    }  # fmt: skip


def run_benchmark(split: str, cases_dir: Path | None = None, scheme: RankScheme = RANK_SCHEME) -> list[dict[str, Any]]:
    data = json.loads(((cases_dir or CASES_ROOT) / split / "cases-v1.json").read_text(encoding="utf-8"))
    rows = []
    for case in data["cases"]:
        started = time.perf_counter()
        if case.get("cache"):  # a re-run over the same SQLite cache; only the second run is scored
            with tempfile.TemporaryDirectory() as tmp:
                database = SQLiteDatabase(Path(tmp).resolve() / "bench.db")
                database.apply_migrations()
                cache = SQLiteJobModelCache(database)
                asyncio.run(_drive(case, cache, scheme))
                started = time.perf_counter()
                report, files = asyncio.run(_drive(case, cache, scheme))
        else:
            report, files = asyncio.run(_drive(case, None, scheme))
        rows.append(_score(case, report, files, (time.perf_counter() - started) * 1000))
    return rows


def _share(pairs: Sequence[list[int]]) -> float:
    total = sum(p[1] for p in pairs)
    return round(sum(p[0] for p in pairs) / total, 4) if total else 1.0


def _baseline_p50() -> float:
    """The recorded p50, or 0.0 when there is no usable baseline (never a failure)."""
    try:
        return round(float(json.loads(BASELINE.read_text(encoding="utf-8"))["p50_ms"]), 2)
    except (OSError, ValueError, KeyError, TypeError):
        return 0.0


def summarize(rows: Sequence[dict[str, Any]]) -> dict[str, float]:
    postings = sum(r["postings"] for r in rows) or 1
    ranked = [r["rank"] for r in rows if r["rank"] is not None]
    return {
        "route_accuracy": round(sum(r["route"] for r in rows) / len(rows), 4) if rows else 0.0,
        "rank_accuracy": round(statistics.mean(ranked), 4) if ranked else 0.0,
        "jd_found": _share([r["jd"] for r in rows]),
        "chunk_accuracy": _share([r["chunks"] for r in rows]),
        "extraction_accuracy": _share([r["fields"] for r in rows]),
        "calls_per_posting": round(sum(r["calls"] for r in rows) / postings, 4),
        "max_calls_per_posting": max((r["calls"] / max(r["postings"], 1) for r in rows), default=0.0),
        "jobspy_requests_per_run": max((r["requests"] for r in rows), default=0),
        "deterministic_share": round(sum(r["deterministic"] for r in rows) / postings, 4),
        "p50_ms": round(statistics.median([r["ms"] for r in rows]), 2) if rows else 0.0,
        "baseline_p50_ms": _baseline_p50(),
    }


def passes(h: dict[str, float]) -> bool:
    return (
        meets("11-pipeline", h) and h["max_calls_per_posting"] <= 2 and h["jobspy_requests_per_run"] == 1
    )  # fmt: skip


_ROWS = tuple((k.replace("_", " "), k) for k in (
    "route_accuracy", "rank_accuracy", "jd_found", "chunk_accuracy", "extraction_accuracy", "calls_per_posting",
    "jobspy_requests_per_run", "deterministic_share", "p50_ms", "baseline_p50_ms",
))  # fmt: skip
