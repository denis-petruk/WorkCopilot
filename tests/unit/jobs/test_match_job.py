"""Python match rule: hard fails or required-skill coverage below 60% skip (S11-08)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from job_automation.candidate.domain.models import WorkAuthorization
from job_automation.jobs.domain.models import JobModel, SkillReq
from job_automation.jobs.domain.policies import Qualification, match_job


def _Auth(country_code: str, authorized: bool = True, requires_sponsorship: bool | None = None) -> WorkAuthorization:  # noqa: N802
    return WorkAuthorization(
        country_code=country_code,
        authorized=authorized,
        requires_sponsorship=requires_sponsorship,
        confirmed_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


YEARS = {"python": 5, "sql": 2}


def supported(item: Qualification) -> bool:
    held = YEARS.get(item.name.casefold())
    return held is not None and (item.minimum_years is None or Decimal(held) >= item.minimum_years)


def evidence(*auths: WorkAuthorization) -> tuple[Callable[[Qualification], bool], tuple[WorkAuthorization, ...]]:
    return supported, auths


def skills(*names: str) -> tuple[SkillReq, ...]:
    return tuple(SkillReq(name=name) for name in names)


@pytest.mark.parametrize(
    ("model", "reason"),
    [
        (JobModel(countries=("US",), sponsorship="not_offered"), "hard_visa"),
        (JobModel(countries=("US",), sponsorship="offered"), "hard_country"),
        (JobModel(countries=("US",)), "hard_country"),
        (JobModel(countries=(" ca",), clearance_required=True), "hard_clearance"),
        (JobModel(required_skills=(SkillReq(name="SQL", min_years=4),)), "hard_years"),
        (JobModel(required_skills=skills("Python", "Go")), "skills_below_60"),
    ],
)
def test_each_skip_reason(model: JobModel, reason: str) -> None:  # S11-08
    result = match_job(model, evidence(_Auth("CA")))
    assert (result.route, result.reason) == ("skip", reason)


def test_sixty_percent_boundary_proceeds() -> None:  # S11-08
    model = JobModel(required_skills=skills("Python", "SQL", "Go", "Rust", "Java"))
    evidence_ = (lambda q: q.name in ("Python", "SQL", "Go"), ())
    result = match_job(model, evidence_)
    assert (result.route, result.reason, result.coverage) == ("proceed", None, 0.6)


def test_no_required_skills_and_general_years_proceed_unchecked() -> None:  # S11-08
    result = match_job(JobModel(min_years=7, countries=("CA",)), evidence(_Auth("CA")))
    assert (result.route, result.coverage, result.unchecked) == ("proceed", 1.0, ("min_years",))
    bare = match_job(JobModel(required_skills=skills("Python")), evidence())
    assert (bare.route, bare.unchecked) == ("proceed", ("Python",))


def test_match_job_requires_sponsorship_not_offered_skips() -> None:
    model = JobModel(countries=("CA",), sponsorship="not_offered")
    result = match_job(model, evidence(_Auth("CA", requires_sponsorship=True)))
    assert (result.route, result.reason) == ("skip", "hard_visa")


@pytest.mark.parametrize("needs", [None, False])
def test_match_job_sponsorship_none_unchanged(needs: bool | None) -> None:
    model = JobModel(countries=("CA",), sponsorship="not_offered")
    result = match_job(model, evidence(_Auth("CA", requires_sponsorship=needs)))
    assert (result.route, result.reason) == ("proceed", None)
