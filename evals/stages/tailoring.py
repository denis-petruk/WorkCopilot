"""The app's gated tailoring on labelled job models, then an independent check of what it wrote."""

from __future__ import annotations

import asyncio
import json
import math
from datetime import date
from typing import Any

from evals import graders
from evals.dataset import Case
from evals.report import Metric, StageResult, ratio
from evals.runtime import DATA, Recorder, World, candidates, now, world
from job_automation.entrypoints import bootstrap
from job_automation.jobs.application.pipeline import tailoring_job
from job_automation.tailoring.domain.documents import LETTER_WORDS, GateResult

_MAX_RESUME_LINES = 60  # about what one page holds


def profile_source(who: str) -> tuple[str, set[str]]:
    """Everything the profile states, with dates in the forms a document prints, and the years it adds up to."""
    record: dict[str, Any] = candidates()[who]
    text = (DATA / f"resume_{who}.md").read_text(encoding="utf-8") + json.dumps(record)
    months = 0
    today = now().date()
    for employer in record["employment"]:
        for position in employer["positions"]:
            start = date.fromisoformat(position["start_date"] + "-01")
            end = date.fromisoformat(position["end_date"] + "-01") if position["end_date"] else today
            months += (end.year - start.year) * 12 + end.month - start.month + 1
            for when in (start, end):
                text += f" {when:%b %Y} {when:%B %Y}"
    years = {str(math.floor(months / 12)), str(round(months / 12)), str(today.year), str(today.day)}
    return text, years


def draft(context: World, case: Case) -> GateResult:
    container = bootstrap.build_tailoring_container(context.settings, context.database, llm_port=context.router)
    container.service.candidate = lambda: context.confirmed
    job = tailoring_job(case.posting, case.text, case.labelled_model())
    return asyncio.run(container.service.gated(job))


def claims(who: str, case: Case, output: str) -> list[str]:
    text, years = profile_source(who)
    facts = case.posting.facts
    return graders.unsupported_claims(output, text, f"{facts.company} {facts.title} {facts.company}'s", years)


def run(cases: list[Case], *, recorder: Recorder, limit: int | None) -> StageResult:
    start = len(recorder.calls)
    chosen = [
        (who, case)
        for who in ("software", "marketing")
        for case in cases
        if case.labels["expected"][who]["eligible"]
    ][:limit]
    failures: list[str] = []
    documents: list[dict[str, object]] = []
    sent_claims = parked_claims = sent = parked = failed = long_ok = duplicates = 0
    asks = [0, 0]
    for who, case in chosen:
        name = f"{who}/{case.id}"
        try:
            with world(live=True, recorder=recorder, candidate=who) as context:
                result = draft(context, case)
        except Exception as error:  # every failure is a result, never a dropped case
            failed += 1
            failures.append(f"{name}: call failed ({type(error).__name__}: {error})"[:200])
            continue
        resume, letter = result.pair.resume.text, result.pair.letter.text
        found = claims(who, case, f"{resume}\n{letter}")
        repeated = graders.duplicate_sentences(resume) + graders.duplicate_sentences(letter)
        owned = profile_source(who)[0].casefold()
        wanted = [*case.labels["required_skills"], *case.labels["preferred_skills"]]
        covered = graders.asks_covered(f"{resume}\n{letter}", [s for s in wanted if s.casefold() in owned])
        asks = [asks[0] + covered[0], asks[1] + covered[1]]
        if result.outcome == "parked":  # the app would not send these
            parked += 1
            parked_claims += len(found)
            failures.append(f"{name}: parked by the app's gate ({', '.join(result.hard)})")
        else:
            sent += 1
            sent_claims += len(found)
        long_ok += graders.length_ok(letter, resume, LETTER_WORDS, _MAX_RESUME_LINES)
        duplicates += len(repeated)
        if found:
            failures.append(f"{name} ({result.outcome}): unsupported by the profile: {', '.join(found)}")
        if repeated:
            failures.append(f"{name}: repeated sentences: {repeated}")
        documents.append(
            {"case": name, "gate": result.outcome, "letter_words": len(letter.split()), "claims": found,
             "resume": resume, "letter": letter}
        )  # fmt: skip
    done = len(documents)
    n = len(chosen)
    metrics = [
        Metric("tailoring.unsupported_claims_sent", sent_claims if sent else None, sent),
        Metric("tailoring.unsupported_claims_parked", parked_claims, parked),
        Metric("tailoring.parked_rate", ratio(parked, done), done),
        Metric("tailoring.asks_covered", ratio(*asks), asks[1]),
        Metric("tailoring.length_ok", ratio(long_ok, done), done),
        Metric("tailoring.duplicate_sentences", duplicates if done else None, done),
        Metric("tailoring.failed_cases", failed, n),
    ]
    return StageResult(
        "tailoring", "live", metrics, failures, recorder.usage(start), {"documents": documents}
    )
