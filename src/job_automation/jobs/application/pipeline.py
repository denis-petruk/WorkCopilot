"""The pure steps of handling one posting: seen before, whether it is ruled out, and the job the writer gets."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from job_automation.jobs.domain.models import Job, JobModel, ProviderPosting, SkipReason
from job_automation.jobs.domain.policies import AuthorizationFact, legal_skip
from job_automation.orchestration.run_edges import SeenRecord, VersionStamp, worth_another_look
from job_automation.shared.ids import stable_id

GREENHOUSE_CANDIDATE_LIMIT = 20  # one ranked batch across all configured public boards
_ENOUGH_SKILLS: Final = 0.6  # share of the required skills


def posting_key(posting: ProviderPosting) -> str:
    """One stored name per job, whichever of its links was read. The shape is that of the first stored keys."""
    board, _, number = posting.source_id.partition(":")
    host = f"job-boards{'.eu' if '.eu.' in posting.url else ''}.greenhouse.io"
    return (f'{{"company":"{host}/{board}/jobs/{number}?","title":"apply-key",'
            '"location":{"country_code":null,"region":null,"city":"apply-key"}}')


def unhandled(
    postings: Sequence[ProviderPosting], seen: Mapping[str, SeenRecord], versions: VersionStamp
) -> tuple[ProviderPosting, ...]:
    """Postings that still need work. Failed ones go last, so one that keeps failing cannot hold the batch."""
    fresh: dict[str, ProviderPosting] = {}
    retries: dict[str, ProviderPosting] = {}
    for posting in postings:
        key = posting_key(posting)
        record = seen.get(key)
        if record is not None and record.outcome == "failed":
            retries.setdefault(key, posting)
        elif record is None or worth_another_look(record, versions):
            fresh.setdefault(key, posting)
    return (*fresh.values(), *retries.values())


@dataclass(frozen=True, slots=True)
class CandidateFacts:
    """What the owner has confirmed about where they may work. It decides in code and never reaches a model."""

    rights: tuple[AuthorizationFact, ...]
    cleared: bool  # a security clearance is on the profile
    citizen: bool

    @property
    def countries(self) -> frozenset[str]:
        return frozenset(fact.country_code for fact in self.rights)


def ruled_out(model: JobModel, facts: CandidateFacts) -> SkipReason | None:
    """Why not to apply. Legal grounds come first and from confirmed answers only; the rest is the model's reading."""
    if (legal := legal_skip(model, facts.rights)) is not None:
        return legal
    if model.clearance and not (facts.citizen if model.clearance == "citizenship" else facts.cleared):
        return "hard_clearance"
    if model.role_years is not None and model.role_years < (model.min_years or 0):
        return "hard_years"
    if model.lacks_degree:
        return "hard_degree"
    held = sum(bool(skill.shown_by) for skill in model.required_skills)
    too_few = held < _ENOUGH_SKILLS * len(model.required_skills)
    return "skills_below_60" if too_few or model.other_profession else None


def tailoring_job(posting: ProviderPosting, jd_text: str, model: JobModel) -> Job:
    return Job(
        job_id=stable_id("pipeline-job", posting_key(posting)), posting=posting, text=jd_text, asks=model
    )


@dataclass(frozen=True)
class Scored:
    """A posting worth applying to, with what the writer needs."""

    posting: ProviderPosting
    identity: str
    key: str
    jd: str
    model: JobModel


def rank(scored: Sequence[Scored]) -> list[Scored]:
    """Best fit first; equal ones keep the order they were found in."""
    return sorted(scored, key=lambda item: -item.model.score)
