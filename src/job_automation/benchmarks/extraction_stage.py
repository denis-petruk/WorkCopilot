"""Stage 16 runner (``bench 16-extraction``): recorded model answers offline, local Ollama with ``--live``."""

from __future__ import annotations

import asyncio
import json
import re
import statistics
import time
from collections import Counter
from collections.abc import Iterable
from functools import cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from job_automation.benchmarks import extraction_corpus as corpus
from job_automation.benchmarks.runner import meets
from job_automation.candidate.domain.extraction import match_text, validate_and_normalize_extraction
from job_automation.candidate.domain.intake import ExtractedResume
from job_automation.infrastructure.llm.job_inference import (
    LLMJobModelExtractor,
    chunk_jd,
    inherit_country,
    is_generic_name,
)
from job_automation.infrastructure.llm.resume_parser import LLMResumeParser
from job_automation.jobs.application.pipeline import model_requirements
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


def _norm(text: str) -> str:
    """Normalised matching: bullet stripped, whitespace collapsed, casefolded."""
    return " ".join(re.sub(r"^\s*(?:[-*•]+|\d+[.)])\s+", "", text).split()).casefold()


async def _job(post: Any) -> dict[str, Any]:
    llm = _Counted(_llm({post.key: list(post.answers)}))
    started = time.perf_counter()
    alt_total = sum(len(g) for g in post.non_skill_requirements)
    v8_total = (
        len(post.forbidden_requirements)
        + len(post.recalled_skills)
        + int(bool(post.expected_countries))
        + int(post.expected_sponsorship is not None)
    )
    row: dict[str, Any] = {
        "kind": "job", "fail": "", "any_of": [0, len(post.any_of)], "evidence": [0, 0],
        "req_lines": [0, len(post.requirements)], "duty_lines": [0, len(post.duties)],
        "alternatives": [0, alt_total], "generic": 0, "v8_checks": [0, v8_total],
    }  # fmt: skip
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
        have = {_norm(t) for t in model.requirements}
        row["req_lines"][0] = sum(_norm(t) in have for t in post.requirements)
        row["duty_lines"][0] = sum(_norm(t) in {_norm(d) for d in model.duties} for t in post.duties)
        stated = {_norm(a) for item in model.non_skill_requirements for a in item.any_of}
        row["alternatives"][0] = sum(_norm(a) in stated for group in post.non_skill_requirements for a in group)
        names = [s.name for s in model.required_skills] + list(model.preferred_skills)
        row["generic"] = sum(is_generic_name(n) for n in names)
        req_skills = {s.name.casefold() for s in model.required_skills}
        v8_ok = sum(not any(_norm(f) in line for line in have) for f in post.forbidden_requirements)
        v8_ok += sum(skill.casefold() in req_skills for skill in post.recalled_skills)
        if post.expected_countries:
            v8_ok += inherit_country(model.countries, post.posting_country) == post.expected_countries
        if post.expected_sponsorship is not None:
            v8_ok += model.sponsorship == post.expected_sponsorship
        row["v8_checks"][0] = v8_ok
    return row | {"calls": llm.calls, "ms": (time.perf_counter() - started) * 1000}


async def _resume(res: Any) -> dict[str, Any]:
    started = time.perf_counter()
    row: dict[str, Any] = {
        "kind": "resume", "fail": "", "section": [0, len(res.section)], "bullets": [0, len(res.bullets)],
    }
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
        rows = [await _job(p) for n, p in enumerate(built.postings) if (p.split or SPLITS[n % 2]) == split]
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
        "requirement_line_recall": _share(r["req_lines"] for r in jobs),
        "duty_recall": _share(r["duty_lines"] for r in jobs),
        "alternatives_kept": _share(r["alternatives"] for r in jobs),
        "generic_names": float(sum(r["generic"] for r in jobs)),
        "v8_checks": _share(r["v8_checks"] for r in jobs),
        "section_recall": _share(r["section"] for r in rows if r["kind"] == "resume"),
        "bullet_recall": _share(r["bullets"] for r in rows if r["kind"] == "resume"),
        "calls_per_item": round(sum(r["calls"] for r in jobs) / max(len(jobs), 1), 4),
        "failure_rate": round(sum(causes.values()) / max(len(rows), 1), 4),
        "fail_schema": causes["schema"], "fail_llm": causes["llm"], "fail_empty": causes["empty"],
        "p50_ms": round(statistics.median([r["ms"] for r in rows]), 2) if rows else 0.0,
        "live": float(_llm is not Recorded),
    }  # fmt: skip


_V7_DEFAULTS = {"requirement_line_recall": 1.0, "duty_recall": 1.0, "alternatives_kept": 1.0, "generic_names": 0.0}


def passes(h: dict[str, float]) -> bool:
    if h["live"]:
        return h["failure_rate"] < 0.02 and h["bullet_recall"] >= 0.9
    return (
        meets("16-extraction", _V7_DEFAULTS | h)
        and h["calls_per_item"] <= 1.02
        and h["failure_rate"] == 0.0
        and h.get("generic_names", 0) == 0
        and h.get("v8_checks", 1.0) == 1.0
    )  # fmt: skip


_ROWS = tuple((k.replace("_", " "), k) for k in (
    "any_of_accuracy", "evidence_verbatim", "requirement_line_recall", "duty_recall", "alternatives_kept",
    "generic_names", "v8_checks", "section_recall", "bullet_recall", "calls_per_item", "failure_rate",
    "fail_schema", "fail_llm", "fail_empty", "p50_ms",
))  # fmt: skip
