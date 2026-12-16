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
from job_automation.candidate.domain.extraction import (
    map_extracted_resume_indexed,
    match_text,
    project_tech_stacks,
    validate_and_normalize_extraction,
)
from job_automation.candidate.domain.intake import ExtractedResume
from job_automation.candidate.domain.models import Candidate, Location
from job_automation.candidate.domain.privacy import extract_and_scrub_local_pii, sanitize_redacted_values
from job_automation.infrastructure.llm.job_inference import (
    LLMJobModelExtractor,
    chunk_jd,
    inherit_country,
    is_generic_name,
)
from job_automation.infrastructure.llm.resume_parser import LLMResumeParser, ResumeExtraction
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


_PLANNED_POSITION_TERMS = ("planned", "current study", "not yet verified", "graphrag")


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


def _has_parity_checks(res: Any) -> bool:
    return bool(
        res.forbidden_skills
        or res.expected_skills
        or res.expected_categories
        or res.expected_positions
        or res.expected_education
        or res.expected_credentials
        or res.expected_project_highlights
        or res.expected_project_tech_stacks
        or res.expected_header_location is not None
    )


def _parity_total(res: Any) -> int:
    if not _has_parity_checks(res):
        return 1
    return (
        len(res.expected_skills)
        + len(res.expected_categories)
        + len(res.expected_positions)
        + len(res.expected_education)
        + len(res.expected_credentials)
        + len(res.expected_project_highlights)
        + len(res.expected_project_tech_stacks)
        + int(res.expected_header_location is not None)
        + int(bool(res.forbidden_skills))
    )


def _position_location_matches(pos_location: object, expected_loc: str | None) -> bool:
    if expected_loc is None:
        return True
    if expected_loc == "remote":
        return pos_location == "remote"
    if not isinstance(pos_location, Location):
        return False
    return f"{pos_location.city}, {pos_location.region}" == expected_loc or pos_location.city == expected_loc


def _evaluate_resume_parity(res: Any, candidate: Candidate, leaks: int, row: dict[str, Any]) -> list[int]:
    if not _has_parity_checks(res):
        ok = int(row["section"][0] == row["section"][1] and row["bullets"][0] == row["bullets"][1])
        return [ok, 1]
    cand_skills = {match_text(s.name): s for s in candidate.skills}
    ok = sum(1 for name in res.expected_skills if match_text(name) in cand_skills)
    ok += sum(
        1
        for name, cat in res.expected_categories
        if (sk := cand_skills.get(match_text(name))) is not None and sk.source_category == cat
    )
    ok += sum(
        1
        for company, title, expected_loc in res.expected_positions
        if any(
            match_text(emp.company) == match_text(company)
            and match_text(pos.title) == match_text(title)
            and _position_location_matches(pos.location, expected_loc)
            for emp in candidate.employment
            for pos in emp.positions
        )
    )
    ok += sum(
        1
        for inst, cred, prog in res.expected_education
        if any(
            match_text(edu.institution) == match_text(inst) and edu.credential == cred and edu.program == prog
            for edu in candidate.education
        )
    )
    ok += sum(
        1
        for cred_name, issuer in res.expected_credentials
        if any(match_text(c.name) == match_text(cred_name) and c.issuer == issuer for c in candidate.credentials)
    )
    ok += sum(
        1
        for proj_name, snippet in res.expected_project_highlights
        if any(
            match_text(p.name) == match_text(proj_name)
            and any(snippet.casefold() in h.casefold() for h in p.highlights)
            for p in candidate.projects
        )
    )
    ok += sum(
        1
        for proj_name, stack in res.expected_project_tech_stacks
        if any(
            match_text(p.name) == match_text(proj_name)
            and p.tech_stack is not None
            and stack.casefold() in p.tech_stack.casefold()
            for p in candidate.projects
        )
    )
    if res.expected_header_location is not None:
        exp_city, exp_region = res.expected_header_location
        loc = candidate.personal_info.location
        ok += int(loc is not None and loc.city == exp_city and loc.region == exp_region)
    if res.forbidden_skills:
        ok += int(leaks == 0)
    return [ok, _parity_total(res)]


async def _resume(res: Any) -> dict[str, Any]:
    started = time.perf_counter()
    wire_chars = [0, 0]
    if res.bloated_answer is not None:
        compact_wire = json.dumps(res.answer, ensure_ascii=False, separators=(",", ":"))
        bloated_wire = json.dumps(res.bloated_answer, ensure_ascii=False, separators=(",", ":"))
        wire_chars = [len(compact_wire), len(bloated_wire)]
    row: dict[str, Any] = {
        "kind": "resume", "fail": "", "section": [0, len(res.section)], "bullets": [0, len(res.bullets)],
        "planned_skill_leaks": 0, "parsing_checks": [0, _parity_total(res)], "wire_chars": wire_chars,
    }  # fmt: skip
    try:
        local_pii = extract_and_scrub_local_pii(res.text)
        if _llm is Recorded:
            if "complete" in res.answer:
                kept = ResumeExtraction.model_validate(res.answer)
                raw = sanitize_redacted_values(kept.model_dump(exclude_unset=True, exclude={"complete"}))
                extracted = ExtractedResume.model_validate(raw)
            else:
                salvaged = salvage(ExtractedResume, res.answer)
                if salvaged is None:
                    raise CandidateInvariantError("candidate:invalid_extracted_field")
                extracted = salvaged
        else:
            extracted = await LLMResumeParser(_llm({})).extract(res.text)
        data = validate_and_normalize_extraction(extracted, source_text=res.text).payload
        candidate, _, _ = map_extracted_resume_indexed(
            data, local_pii, tech_stacks=project_tech_stacks(res.text), source_text=res.text,
        )
    except (LLMSchemaError, ValidationError):
        row["fail"] = "schema"
    except LLMError:
        row["fail"] = "llm"
    except Exception:  # noqa: BLE001 - any other extraction error is one cause: the résumé was unusable
        row["fail"] = "empty"
    else:
        names = {match_text(s.name) for s in data.skills or []}
        entries = {match_text(s) for e in data.experience or [] for s in e.skills or []}
        all_entry_skills = {
            match_text(s)
            for group in (data.experience, data.projects, data.education, data.credentials)
            for item in (group or [])
            for s in (item.skills or [])
        }
        cand_names = {match_text(s.name) for s in candidate.skills}
        all_skill_keys = names | all_entry_skills | cand_names
        leaks = sum(1 for name in res.forbidden_skills if match_text(name) in all_skill_keys)
        # F1: planned/study headings must never become employment positions (leadership recovery).
        leaks += sum(
            1
            for emp in candidate.employment
            for pos in emp.positions
            if any(term in f"{emp.company} {pos.title}".casefold() for term in _PLANNED_POSITION_TERMS)
        )
        row["planned_skill_leaks"] = leaks
        row["section"] = [sum(match_text(n) in names for n in res.section), len(res.section)]
        row["bullets"] = [sum(match_text(n) in names | entries for n in res.bullets), len(res.bullets)]
        row["parsing_checks"] = _evaluate_resume_parity(res, candidate, leaks, row)
    return row | {"ms": (time.perf_counter() - started) * 1000}


@cache
def _corpus() -> Any:
    return corpus.build_corpus()


def run_benchmark(split: str, cases_dir: Path | None = None) -> list[dict[str, Any]]:
    async def drive() -> list[dict[str, Any]]:
        built = _corpus()
        rows = [await _job(p) for n, p in enumerate(built.postings) if (p.split or SPLITS[n % 2]) == split]
        return rows + [await _resume(r) for n, r in enumerate(built.resumes) if (r.split or SPLITS[n % 2]) == split]

    return asyncio.run(drive())


def _share(pairs: Iterable[list[int]]) -> float:
    pairs = list(pairs)
    total = sum(p[1] for p in pairs)
    return round(sum(p[0] for p in pairs) / total, 4) if total else 1.0


def summarize(rows: list[dict[str, Any]]) -> dict[str, float]:
    jobs = [r for r in rows if r["kind"] == "job"]
    resumes = [r for r in rows if r["kind"] == "resume"]
    causes = Counter(r["fail"] for r in rows if r["fail"])
    wire_compact = sum(r["wire_chars"][0] for r in resumes if r["wire_chars"][1] > 0)
    wire_bloated = sum(r["wire_chars"][1] for r in resumes if r["wire_chars"][1] > 0)
    return {
        "any_of_accuracy": _share(r["any_of"] for r in jobs), "evidence_verbatim": _share(r["evidence"] for r in jobs),
        "requirement_line_recall": _share(r["req_lines"] for r in jobs),
        "duty_recall": _share(r["duty_lines"] for r in jobs),
        "alternatives_kept": _share(r["alternatives"] for r in jobs),
        "generic_names": float(sum(r["generic"] for r in jobs)),
        "v8_checks": _share(r["v8_checks"] for r in jobs),
        "section_recall": _share(r["section"] for r in resumes),
        "bullet_recall": _share(r["bullets"] for r in resumes),
        "planned_skill_leaks": float(sum(r["planned_skill_leaks"] for r in resumes)),
        "resume_parsing_accuracy": _share(r["parsing_checks"] for r in resumes),
        "wire_token_reduction": round(1.0 - (wire_compact / wire_bloated), 4) if wire_bloated else 0.0,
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
        and h["planned_skill_leaks"] == 0
        and h["resume_parsing_accuracy"] == 1.0
        and h["wire_token_reduction"] >= 0.25
    )  # fmt: skip


_ROWS = tuple((k.replace("_", " "), k) for k in (
    "any_of_accuracy", "evidence_verbatim", "requirement_line_recall", "duty_recall", "alternatives_kept",
    "generic_names", "v8_checks", "section_recall", "bullet_recall", "planned_skill_leaks",
    "resume_parsing_accuracy", "wire_token_reduction", "calls_per_item", "failure_rate",
    "fail_schema", "fail_llm", "fail_empty", "p50_ms",
))  # fmt: skip
