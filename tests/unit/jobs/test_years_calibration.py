"""Years calibration before the strict years rule (stage-35 D7, D8; stage-28 D3/D4/D2/D7 unchanged)."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from job_automation.candidate.domain.models import WorkAuthorization
from job_automation.jobs.application.pipeline import posting_key, precheck_route
from job_automation.jobs.domain.models import (
    JobAlias,
    JobModel,
    JobPostingFacts,
    JobSourceKey,
    NonSkillRequirement,
    ProviderPosting,
    SkillReq,
)
from job_automation.jobs.domain.policies import (
    MATCHER_VERSION,
    CandidateBackground,
    Qualification,
    calibrate_min_years,
    match_job,
)
from job_automation.orchestration.run_edges import SeenRecord, VersionStamp


def _held(*names: str) -> tuple[Callable[[Qualification], bool], tuple[WorkAuthorization, ...]]:
    return (lambda item: item.name in names), ()


def test_preferred_years_do_not_hard_skip() -> None:  # S35-03
    model = JobModel(
        min_years=5, required_skills=(SkillReq(name="Python"),), requirements=("5+ years of Python preferred",)
    )
    result = match_job(model, _held("Python"), CandidateBackground(24, ()))
    assert (result.route, result.reason) == ("proceed", None)
    assert result.years_reason == "preferred_ignored"
    assert result.model_dump(mode="json")["years_reason"] == "preferred_ignored"


def test_range_years_use_lower_bound() -> None:  # S35-03
    model = JobModel(min_years=4, requirements=("2-4 years of professional experience",))
    result = match_job(model, _held(), CandidateBackground(30, ()))
    assert (result.route, result.years.required, result.years.status) == ("proceed", 2, "met")
    assert result.years_reason == "range_lower"


def test_required_years_short_still_hard_skips() -> None:  # S35-03
    model = JobModel(min_years=3, requirements=("Minimum 3 years required",))
    result = match_job(model, _held(), CandidateBackground(24, ()))
    assert (result.route, result.reason, result.years.status) == ("skip", "hard_years", "missing")
    assert result.years_reason == "required"
    bare = match_job(JobModel(min_years=3), _held(), CandidateBackground(24, ()))
    assert (bare.reason, bare.years_reason) == ("hard_years", "no_quote")


def _alt(kind: str, *any_of: str) -> NonSkillRequirement:
    return NonSkillRequirement(kind=kind, line=" or ".join(any_of), any_of=any_of)  # type: ignore[arg-type]


def test_alternative_rules_unchanged() -> None:  # S35-03
    stray = JobModel(
        min_years=5,
        requirements=("5 years of experience",),
        non_skill_requirements=(_alt("experience", "5 years"), _alt("experience", "a portfolio")),
    )
    assert match_job(stray, _held(), CandidateBackground(24, ())).reason == "hard_years"
    other = JobModel(
        min_years=3,
        requirements=("Bachelor's degree or 2 years of experience, and 3 years required",),
        non_skill_requirements=(_alt("degree", "Bachelor's degree", "2 years of experience"),),
    )
    assert match_job(other, _held(), CandidateBackground(24, (("bachelor", False),))).reason == "hard_years"
    same = JobModel(
        min_years=2,
        requirements=("Bachelor's degree or 2 years of experience",),
        non_skill_requirements=(_alt("degree", "Bachelor's degree", "2 years of experience"),),
    )
    kept = match_job(same, _held(), CandidateBackground(6, (("bachelor", False),)))
    assert (kept.route, kept.years.status) == ("proceed", "met_by_alternative")
    undated = JobModel(min_years=1, requirements=("1+ years of experience",))
    assert match_job(undated, _held(), CandidateBackground(None, ())).reason == "hard_years"


@pytest.mark.parametrize(
    ("minimum", "quote", "expected"),
    [
        (5, "5+ years preferred", (None, "preferred_ignored")),
        (3, "Nice to have: 3 years of Go", (None, "preferred_ignored")),
        (4, "2 to 4 years of experience", (2, "range_lower")),
        (3, "3+ years of experience", (3, "required")),
        (3, None, (3, "no_quote")),
        (None, "3 years", (None, "no_quote")),
    ],
)
def test_calibrate_min_years_table(minimum: int | None, quote: str | None, expected: tuple[int | None, str]) -> None:
    assert calibrate_min_years(minimum, quote) == expected


def test_old_hard_years_skip_reevaluated() -> None:  # S35-03
    item = ProviderPosting(
        alias=JobAlias(
            source=JobSourceKey(provider="indeed", provider_job_id="job-1"), url="https://www.indeed.com/viewjob?jk=1"
        ),
        facts=JobPostingFacts(title="Python Developer", company="Example", remote_country_codes=()),
        description="Synthetic description.",
        apply_url="https://jobs.example.test/1",
    )
    old = VersionStamp(extractor="e-1", matcher="matcher-v1", catalog_rev="c", profile_rev="p")
    seen = {posting_key(item): SeenRecord(outcome="skipped", reason="hard_years", stamp=old, retries=0, docs=())}
    current = VersionStamp(extractor="e-1", matcher=MATCHER_VERSION, catalog_rev="c", profile_rev="p")
    assert MATCHER_VERSION == "matcher-v3"
    assert precheck_route(item, set(), seen, lambda _: False, current).route == "reevaluate"
