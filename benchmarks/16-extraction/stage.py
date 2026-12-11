"""Stage 16 runner (``bench 16-extraction``): recorded model answers offline, local Ollama with ``--live``."""

from __future__ import annotations

import asyncio
import json
import statistics
import time
from collections import Counter
from collections.abc import Iterable
from functools import cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from job_automation.bench import _module
from job_automation.candidate.extraction import match_text, validate_and_normalize_extraction
from job_automation.candidate.intake_contracts import ExtractedResume
from job_automation.infrastructure.llm.job_inference import LLMJobModelExtractor, chunk_jd
from job_automation.infrastructure.llm.resume_parser import LLMResumeParser
from job_automation.jobs.pipeline import model_requirements
from job_automation.shared.errors import CandidateInvariantError, ExtractionInvalid
from job_automation.shared.llm import (
    LLMError,
    LLMPort,
    LLMRequest,
    LLMResult,
    LLMSchemaError,
    UsageSnapshot,
    salvage,
)

corpus = _module("benchmarks/16-extraction/corpus.py")
SPLITS = ("tuning", "held-out")


class Recorded:
    """Replays the recorded answers of the item whose key is in the request; a retry gets the next one."""

    def __init__(self, answers: dict[str, list[object]]) -> None:
        self.answers = answers

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        queue = next(q for key, q in self.answers.items() if key in request.messages[-1].content)
        payload = queue.pop(0) if len(queue) > 1 else queue[0]
        try:
            parsed = schema.model_validate(payload)
        except ValidationError as exc:
            error = LLMSchemaError("recorded:schema")
            error.raw_text = json.dumps(payload)
            raise error from exc
        usage = UsageSnapshot(calls=1, prompt_tokens=1, completion_tokens=1)
        return LLMResult(request_id=request.request_id, parsed=parsed, model_name="recorded", usage=usage)


_llm: Any = Recorded  # ``--live`` swaps in an Ollama adapter


class _Counted:
    def __init__(self, inner: LLMPort) -> None:
        self.inner, self.calls = inner, 0

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        self.calls += 1
        return await self.inner.invoke(request, schema)


async def _job(post: Any) -> dict[str, Any]:
    llm = _Counted(_llm({post.key: list(post.answers)}))
    started = time.perf_counter()
    row: dict[str, Any] = {"kind": "job", "fail": "", "any_of": [0, len(post.any_of)], "evidence": [0, 0]}
    try:
        model = await LLMJobModelExtractor(llm).extract(chunk_jd(post.text, corpus.SKILLS))
    except ExtractionInvalid as exc:
        row["fail"] = exc.code
    else:
        found = model_requirements(model)
        lines = {line.strip() for line in post.text.splitlines()}
        want = {frozenset(n.casefold() for n in group) for group in post.any_of}
        got = {frozenset(t.name.casefold() for t in g.terms) for g in found.professional if g.operator == "any_of"}
        row["any_of"] = [len(want & got), len(want | got)]
        quotes = [(t.name, t.evidence.quote) for g in found.professional for t in g.terms]
        quotes += [("years", e.evidence.quote) for e in found.experience]
        ok = sum(q in lines and (n == "years" or n.casefold() in q.casefold()) for n, q in quotes)
        row["evidence"] = [ok, len(quotes)]
    return row | {"calls": llm.calls, "ms": (time.perf_counter() - started) * 1000}


async def _resume(res: Any) -> dict[str, Any]:
    started = time.perf_counter()
    row: dict[str, Any] = {"kind": "resume", "fail": "", "section": [0, len(res.section)], "bullets": [0, len(res.bullets)]}
    try:
        if _llm is Recorded:
            extracted = salvage(ExtractedResume, res.answer)
            if extracted is None:
                raise CandidateInvariantError("candidate:invalid_extracted_field")
        else:
            extracted = await LLMResumeParser(_llm({})).extract(res.text)
        data = validate_and_normalize_extraction(extracted, source_text=res.text).payload
    except (LLMSchemaError, ValidationError):
        row["fail"] = "schema"
    except LLMError:
        row["fail"] = "llm"
    except Exception:  # noqa: BLE001 - any other extraction error is one cause: the résumé was unusable
        row["fail"] = "empty"
    else:
        names = {match_text(s.name) for s in data.skills or []}
        entries = {match_text(s) for e in data.experience or [] for s in e.skills or []}
        row["section"] = [sum(match_text(n) in names for n in res.section), len(res.section)]
        row["bullets"] = [sum(match_text(n) in names | entries for n in res.bullets), len(res.bullets)]
    return row | {"ms": (time.perf_counter() - started) * 1000}


@cache
def _corpus() -> Any:
    return corpus.build_corpus()


def run_benchmark(split: str, cases_dir: Path | None = None) -> list[dict[str, Any]]:
    keep = SPLITS.index(split)

    async def drive() -> list[dict[str, Any]]:
        built = _corpus()
        rows = [await _job(p) for n, p in enumerate(built.postings) if n % 2 == keep]
        return rows + [await _resume(r) for n, r in enumerate(built.resumes) if n % 2 == keep]

    return asyncio.run(drive())


def _share(pairs: Iterable[list[int]]) -> float:
    pairs = list(pairs)
    total = sum(p[1] for p in pairs)
    return round(sum(p[0] for p in pairs) / total, 4) if total else 1.0


def summarize(rows: list[dict[str, Any]]) -> dict[str, float]:
    jobs = [r for r in rows if r["kind"] == "job"]
    causes = Counter(r["fail"] for r in rows if r["fail"])
    return {
        "any_of_accuracy": _share(r["any_of"] for r in jobs), "evidence_verbatim": _share(r["evidence"] for r in jobs),
        "section_recall": _share(r["section"] for r in rows if r["kind"] == "resume"),
        "bullet_recall": _share(r["bullets"] for r in rows if r["kind"] == "resume"),
        "calls_per_item": round(sum(r["calls"] for r in jobs) / max(len(jobs), 1), 4),
        "failure_rate": round(sum(causes.values()) / max(len(rows), 1), 4),
        "fail_schema": causes["schema"], "fail_llm": causes["llm"], "fail_empty": causes["empty"],
        "p50_ms": round(statistics.median([r["ms"] for r in rows]), 2) if rows else 0.0,
        "live": float(_llm is not Recorded),
    }  # fmt: skip


def passes(h: dict[str, float]) -> bool:
    if h["live"]:
        return h["failure_rate"] < 0.02 and h["bullet_recall"] >= 0.9
    return (
        h["any_of_accuracy"] >= 0.95 and h["section_recall"] == 1.0 and h["evidence_verbatim"] == 1.0
        and h["calls_per_item"] <= 1.02 and h["failure_rate"] == 0.0
    )  # fmt: skip


_ROWS = tuple((k.replace("_", " "), k) for k in (
    "any_of_accuracy", "evidence_verbatim", "section_recall", "bullet_recall", "calls_per_item", "failure_rate",
    "fail_schema", "fail_llm", "fail_empty", "p50_ms",
))  # fmt: skip
