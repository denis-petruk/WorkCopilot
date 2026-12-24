"""Whether to apply: the legal rules offline from labelled postings, the whole decision live."""

from __future__ import annotations

from evals import graders
from evals.dataset import Case
from evals.report import Metric, StageResult, ratio
from evals.runtime import Recorder, World, world
from evals.stages.extraction import Cache, extract
from job_automation.entrypoints import bootstrap
from job_automation.jobs.application.pipeline import ruled_out
from job_automation.jobs.domain.models import JobModel


def decide(context: World, model: JobModel | None) -> tuple[bool, str | None]:
    """As in a run: confirmed facts rule out in code, then the model's reading counts."""
    assert context.confirmed is not None
    if model is None:
        return False, "extraction_failed"
    reason = ruled_out(model, bootstrap.candidate_facts(context.confirmed))
    return reason is None, reason


def _grade(prefix: str, rows: list[tuple[str, bool, str | None, bool, str | None]]) -> tuple[list[Metric], list[str]]:
    table = graders.confusion((name, want, got) for name, want, _, got, _ in rows)
    skipped = [(w, g) for _, want, w, got, g in rows if not want and not got]
    failures = []
    for name, want, want_reason, got, got_reason in rows:
        if want != got:
            kind = "wrongly eligible" if got else "wrongly skipped"
            failures.append(f"{kind}: {name} (app: {got_reason or 'eligible'}, label: {want_reason or 'eligible'})")
        elif not got and got_reason != want_reason:
            failures.append(f"right skip, other reason: {name} (app: {got_reason}, label: {want_reason})")
    n = table.total
    metrics = [
        Metric(f"eligibility.{prefix}_accuracy", None if table.accuracy is None else round(table.accuracy, 3), n),
        Metric(f"eligibility.{prefix}_wrongly_eligible", len(table.wrongly_eligible) if n else None, n),
        Metric(f"eligibility.{prefix}_wrongly_skipped", len(table.wrongly_skipped) if n else None, n),
        Metric(f"eligibility.{prefix}_true_eligible", table.true_eligible, n),
        Metric(f"eligibility.{prefix}_true_skipped", table.true_skipped, n),
        Metric(
            f"eligibility.{prefix}_skip_reason_match", ratio(sum(w == g for w, g in skipped), len(skipped)),
            len(skipped),
        ),
    ]  # fmt: skip
    return metrics, failures


def run(cases: list[Case], *, live: bool, recorder: Recorder, cache: Cache) -> StageResult:
    """Offline only the legal rules are graded: whether the work fits is the model's own reading."""
    start = len(recorder.calls)
    offline: list[tuple[str, bool, str | None, bool, str | None]] = []
    online: list[tuple[str, bool, str | None, bool, str | None]] = []
    for who in ("software", "marketing"):
        with world(live=live, recorder=recorder, candidate=who) as context:
            if live:
                extract(context, cases, cache, who)
            for case in cases:
                want = case.labels["expected"][who]
                name, reason = f"{who}/{case.id}", want["skip_reason"]
                legal = reason if reason in ("hard_country", "hard_visa", "hard_clearance") else None
                shown = tuple(s.model_copy(update={"shown_by": s.name}) for s in case.labelled_model().required_skills)
                labelled = case.labelled_model().model_copy(update={"required_skills": shown})
                offline.append((name, legal is None, legal, *decide(context, labelled)))
                if live:
                    online.append((name, want["eligible"], reason, *decide(context, cache[who, case.id].model)))
    metrics, failures = _grade("offline", offline)
    if live:
        more, worse = _grade("live", online)
        metrics += more
        failures += [f"live: {f}" for f in worse]
        failures += [f"live: {k}: call failed ({v.error})" for k, v in cache.items() if v.model is None]
    return StageResult("eligibility", "live" if live else "offline", metrics, failures, recorder.usage(start))
