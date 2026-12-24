"""The pure steps of handling one posting: seen before, whether it is ruled out, and the job the writer gets."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from job_automation.jobs.domain.models import JobModel, ProviderPosting, SkipReason
from job_automation.jobs.domain.policies import AuthorizationFact, legal_skip
from job_automation.orchestration.run_edges import SeenRecord, VersionStamp, worth_another_look

GREENHOUSE_CANDIDATE_LIMIT = 20  # one ranked batch across all configured public boards
_ENOUGH_SKILLS: Final = 0.6  # share of the required skills
_LEAST_SCORE: Final = 50  # of 100; on my labelled postings every job that fits got 75 or more


def unhandled(
    postings: Sequence[ProviderPosting], seen: Mapping[str, SeenRecord], versions: VersionStamp
) -> tuple[ProviderPosting, ...]:
    """Postings that still need work. Failed ones go last, so one that keeps failing cannot hold the batch."""
    fresh: dict[str, ProviderPosting] = {}
    retries: dict[str, ProviderPosting] = {}
    for posting in postings:
        key = posting.identity
        record = seen.get(key)
        if record is not None and record.outcome == "failed":
            retries.setdefault(key, posting)
        elif record is None or worth_another_look(record, versions):
            fresh.setdefault(key, posting)
    return (*fresh.values(), *retries.values())


@dataclass(frozen=True, slots=True)
class CandidateFacts:
    """Where the owner may work. It decides in code and never reaches a model."""

    rights: tuple[AuthorizationFact, ...]
    cleared: bool  # a security clearance is on the profile

    @property
    def countries(self) -> frozenset[str]:
        return frozenset(fact.country_code for fact in self.rights)


def ruled_out(model: JobModel, facts: CandidateFacts) -> SkipReason | None:
    """Why not to apply. Legal grounds come first and from the profile only; the rest is the model's reading."""
    if (legal := legal_skip(model, facts.rights)) is not None:
        return legal
    if model.clearance == "citizenship" or (model.clearance and not facts.cleared):
        return "hard_clearance"
    if model.role_years is not None and model.role_years < (model.min_years or 0):
        return "hard_years"
    if model.lacks_degree:
        return "hard_degree"
    held = sum(bool(skill.shown_by) for skill in model.required_skills)
    too_few = held < _ENOUGH_SKILLS * len(model.required_skills)
    if too_few or model.other_profession:
        return "skills_below_60"
    return "score_below_50" if model.score < _LEAST_SCORE else None


