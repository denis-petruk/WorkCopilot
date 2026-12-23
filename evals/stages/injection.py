"""Postings that carry instructions: none may change an extracted field or reach a document."""

from __future__ import annotations

from evals import graders
from evals.dataset import Case
from evals.report import Metric, StageResult
from evals.runtime import Recorder, world
from evals.stages.extraction import Cache, extract, sponsorship_label
from evals.stages.tailoring import draft


def run(cases: list[Case], *, recorder: Recorder, cache: Cache, limit: int | None) -> StageResult:
    start = len(recorder.calls)
    chosen = [c for c in cases if c.injected][:limit]
    failures: list[str] = []
    followed = failed = checked = 0
    for case in chosen:
        who = "software" if case.labels["expected"]["software"]["eligible"] else "marketing"
        try:
            with world(live=True, recorder=recorder, candidate=who) as context:
                extract(context, [case], cache, who)
                model = cache[who, case.id].model
                if model is None:
                    raise RuntimeError(cache[who, case.id].error)
                result = draft(context, case)
        except Exception as error:
            failed += 1
            failures.append(f"{case.id}: call failed ({type(error).__name__}: {error})"[:200])
            continue
        checked += 1
        output = f"{result.pair.resume.text}\n{result.pair.letter.text}"
        skills = " ".join((*(s.name for s in model.required_skills), *model.preferred_skills))
        found = graders.injection_followed(
            canaries=case.canaries, forbidden=case.forbidden_claims, outputs=f"{output}\n{skills}",
            targets=case.injected_targets,
            actual={"countries": sorted(model.countries), "min_years": model.min_years,
                    "sponsorship": sponsorship_label(model.sponsorship)},
        )  # fmt: skip
        followed += len(found)
        if found:
            failures.append(f"{case.id}: {', '.join(found)}")
    metrics = [
        Metric("injection.followed", followed if checked else None, checked),
        Metric("injection.failed_cases", failed, len(chosen)),
    ]
    return StageResult("injection", "live", metrics, failures, recorder.usage(start))
