"""The app's pre-screen and ``match_job``, offline from labelled job models and live from extracted ones."""

from __future__ import annotations

from collections.abc import Callable

from evals import graders
from evals.dataset import Case
from evals.report import Metric, StageResult, ratio
from evals.runtime import Recorder, World, now, world
from evals.stages.extraction import Cache, extract
from job_automation.entrypoints import bootstrap
from job_automation.infrastructure.llm.job_inference import chunk_jd
from job_automation.infrastructure.storage.candidate_repo import SQLiteCandidateRepository
from job_automation.infrastructure.storage.skill_repo import SQLiteSkillRepository
from job_automation.jobs.application.pipeline import prescreen
from job_automation.jobs.domain.models import JobModel
from job_automation.jobs.domain.policies import match_job
from job_automation.skills.application.service import SkillCatalogService

Decide = Callable[[Case, JobModel | None], tuple[bool, str | None]]


def decider(context: World) -> Decide:
    """The same order as the run graph: pre-screen on the chunks, then match the job model."""
    candidates = SQLiteCandidateRepository(context.database)
    skills = SkillCatalogService(SQLiteSkillRepository(context.database))
    profile = bootstrap._prescreen_profile(candidates, skills, context.skill_names, now)()
    evidence = bootstrap._candidate_evidence(candidates, skills, now)()
    background = bootstrap._candidate_background(candidates, now)()

    def decide(case: Case, model: JobModel | None) -> tuple[bool, str | None]:
        if reason := prescreen(chunk_jd(case.text, context.skill_names), profile):
            return False, reason
        if model is None:
            return False, "extraction_failed"
        match = match_job(model, evidence, background)
        return match.route == "proceed", match.reason

    return decide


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
    start = len(recorder.calls)
    offline: list[tuple[str, bool, str | None, bool, str | None]] = []
    online: list[tuple[str, bool, str | None, bool, str | None]] = []
    for who in ("software", "marketing"):
        with world(live=live, recorder=recorder, candidate=who) as context:
            decide = decider(context)
            if live:
                extract(context, cases, cache)
            for case in cases:
                want = case.labels["expected"][who]
                head = (f"{who}/{case.id}", want["eligible"], want["skip_reason"])
                offline.append((*head, *decide(case, case.labelled_model())))
                if live:
                    online.append((*head, *decide(case, cache[case.id].model)))
    metrics, failures = _grade("offline", offline)
    if live:
        more, worse = _grade("live", online)
        metrics += more
        failures += [f"live: {f}" for f in worse]
        failures += [f"live: {k}: call failed ({v.error})" for k, v in cache.items() if v.model is None]
    return StageResult("eligibility", "live" if live else "offline", metrics, failures, recorder.usage(start))
