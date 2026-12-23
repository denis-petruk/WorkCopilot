"""Live extraction through ``chunk_jd`` and ``LLMJobModelExtractor``, graded against the labels."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from evals import graders
from evals.dataset import Case
from evals.report import Metric, StageResult, ratio
from evals.runtime import World
from job_automation.infrastructure.llm.job_inference import LLMJobModelExtractor, chunk_jd
from job_automation.jobs.application.pipeline import with_posting_facts
from job_automation.jobs.domain.models import JobModel


@dataclass
class Extracted:
    model: JobModel | None
    error: str = ""


Cache = dict[str, Extracted]


def extract(world: World, cases: list[Case], cache: Cache) -> Cache:
    """One posting at a time; a failure is kept as a failure and not retried by another stage."""
    extractor = LLMJobModelExtractor(
        world.router, max_tokens=world.settings.job_extraction_max_tokens,
        context_limit=world.settings.llm_num_ctx, timeout_s=world.settings.llm_timeout_s,
    )  # fmt: skip

    async def run() -> None:
        for case in cases:
            if case.id in cache:
                continue
            try:
                model = await extractor.extract(chunk_jd(case.text, world.skill_names))
                cache[case.id] = Extracted(with_posting_facts(model, case.posting.facts, case.text))
            except Exception as error:  # every failure is a result, never a dropped case
                cache[case.id] = Extracted(None, f"{type(error).__name__}: {error}"[:200])

    asyncio.run(run())
    return cache


def sponsorship_label(value: str) -> str:
    return value if value in ("offered", "not_offered") else "unstated"


def run(world: World, cases: list[Case], cache: Cache) -> StageResult:
    start = len(world.recorder.calls)
    extract(world, cases, cache)
    totals = [0, 0, 0, 0]
    skills = [0, 0]
    right = {"country": 0, "years": 0, "sponsorship": 0}
    failures: list[str] = []
    for case in cases:
        want, got = case.labels, cache[case.id]
        model = got.model
        predicted = () if model is None else model.requirements
        counts = graders.line_precision_recall(predicted, want["requirement_lines"])
        totals = [a + b for a, b in zip(totals, counts, strict=True)]
        names = set() if model is None else {s.name.casefold() for s in model.required_skills}
        skills[0] += sum(n.casefold() in names for n in want["required_skills"])
        skills[1] += len(want["required_skills"])
        if model is not None and (missed := [n for n in want["required_skills"] if n.casefold() not in names]):
            got_names = ", ".join(s.name for s in model.required_skills)
            failures.append(f"{case.id}: required skills missed {missed} (got: {got_names})")
        if model is None:
            failures.append(f"{case.id}: call failed ({got.error}); counted as wrong")
            continue
        checks = {
            "country": (sorted(model.countries), sorted(want["countries"])),
            "years": (model.min_years, want["min_years"]),
            "sponsorship": (sponsorship_label(model.sponsorship), want["sponsorship"]),
        }
        for key, (actual, expected) in checks.items():
            right[key] += actual == expected
            if actual != expected:
                failures.append(f"{case.id}: {key} {actual!r}, expected {expected!r}")
        if counts[2] < counts[3] or counts[0] < counts[1]:
            failures.append(
                f"{case.id}: requirement lines {counts[2]}/{counts[3]} found, {counts[1] - counts[0]} extra"
            )
    n = len(cases)
    metrics = [
        Metric("extraction.requirement_precision", ratio(totals[0], totals[1]), totals[1]),
        Metric("extraction.requirement_recall", ratio(totals[2], totals[3]), totals[3]),
        Metric("extraction.required_skill_recall", ratio(*skills), skills[1]),
        Metric("extraction.country_accuracy", ratio(right["country"], n), n),
        Metric("extraction.years_accuracy", ratio(right["years"], n), n),
        Metric("extraction.sponsorship_accuracy", ratio(right["sponsorship"], n), n),
    ]
    return StageResult("extraction", "live", metrics, failures, world.recorder.usage(start))
