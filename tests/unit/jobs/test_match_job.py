"""Python match rule: hard fails or required-skill coverage below 60% skip (S11-08)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import cast

import pytest

from job_automation.candidate.domain.models import WorkAuthorization
from job_automation.jobs.domain.models import (
    DegreeLevel,
    JobModel,
    MatchResult,
    NonSkillKind,
    NonSkillRequirement,
    SkillReq,
)
from job_automation.jobs.domain.policies import CandidateBackground, Qualification, match_job, rank_key

YEARS = {"python": 5, "sql": 2}
HELD = ("python", "sql", "ms sql", "oauth")
# The posting says itself that no skill is needed, so only the other gates decide.
NONE_NEEDED = "No specific skills are required."
BACHELOR = "Bachelor's degree"


def auth(country: str = "CA", sponsorship: bool | None = None, **extra: object) -> WorkAuthorization:
    return WorkAuthorization.model_validate({
        "country_code": country, "authorized": True, "requires_sponsorship": sponsorship,
        "confirmed_at": datetime(2026, 1, 1, tzinfo=UTC), **extra,
    })


def supported(item: Qualification) -> bool:
    name = item.name.casefold()
    return name in HELD and (item.minimum_years is None or Decimal(YEARS.get(name, 0)) >= item.minimum_years)


def job(skills: str = "", **fields: object) -> JobModel:
    """A posting asking for the comma-separated skills; without skills it says that none is needed."""
    required = tuple(SkillReq(name=name) for name in skills.split(",") if name)
    fields.setdefault("requirements", () if required or "required_skills" in fields else (NONE_NEEDED,))
    fields.setdefault("required_skills", required)
    return JobModel.model_validate(fields)


def have(months: int | None = 36, *education: str) -> CandidateBackground:
    """Months of dated experience and degrees, ``"bachelor"`` or ``"bachelor?"`` for one still expected."""
    held = tuple((cast(DegreeLevel, name.rstrip("?")), name.endswith("?")) for name in education)
    return CandidateBackground(months, held)


def alt(*any_of: str, kind: NonSkillKind = "degree") -> NonSkillRequirement:
    return NonSkillRequirement(kind=kind, line=" or ".join(any_of), any_of=any_of)


def run(model: JobModel, background: CandidateBackground | None = None, *auths: WorkAuthorization) -> MatchResult:
    return match_job(model, (supported, auths or (auth(),)), background)


def stated(line: str, *extra: str) -> JobModel:
    return job("Python", degree=BACHELOR, requirements=(line, *extra), stated_lines=(line,))


GROUPS = job("Azure SQL,MS SQL,JWT,OAuth,RBAC,Python", requirements=(
    "Azure SQL, MS SQL, or similar", "JWT, OAuth, or RBAC", "Python",
))
_NO_SPONSOR = job(countries=("CA",), sponsorship="not_offered")
_RESUME_HOME = auth(sponsorship=False, source="resume_default")


# Work eligibility: every case stays, a wrong answer here is a false statement in the owner's name.
@pytest.mark.parametrize(
    ("model", "who", "reason"),
    [
        (job(countries=("US",), sponsorship="not_offered"), auth(), "hard_visa"),
        (job(countries=("US",), sponsorship="offered"), auth(), "hard_country"),
        (job(countries=("US",)), auth(), "hard_country"),
        (job(countries=("US", "Canada")), auth(), None),  # one authorized country is enough
        (job(countries=(" ca",), clearance_required=True), auth(), "hard_clearance"),
        (_NO_SPONSOR, auth(sponsorship=True), "hard_visa"),
        (_NO_SPONSOR, auth(sponsorship=None), None),
        (_NO_SPONSOR, auth(sponsorship=False), None),
        (_NO_SPONSOR, _RESUME_HOME, None),
        (job(countries=("US",)), _RESUME_HOME, "hard_country"),
    ],
)
def test_eligibility_gates(model: JobModel, who: WorkAuthorization, reason: str | None) -> None:
    assert run(model, None, who).reason == reason


@pytest.mark.parametrize(
    ("model", "background", "reason", "years", "degree"),
    [
        (job("Python,Go"), None, "skills_below_60", "not_required", "not_required"),
        (job("Python,SQL,MS SQL,Go,Rust"), None, None, "not_required", "not_required"),  # exactly 60%
        (job(min_years=7, required_skills=()), have(84), "no_required_skills", "met", "not_required"),
        (job(min_years=3), have(36), None, "met", "not_required"),  # strict boundary
        (job(min_years=3), have(35), "hard_years", "missing", "not_required"),
        (job(min_years=1), have(None), "hard_years", "missing", "not_required"),  # undated: fail closed
        (job(min_years=7), None, None, "unknown", "not_required"),
        (job("Go", min_years=5), have(26), "hard_years", "missing", "not_required"),  # years before coverage
        # an inferred degree only informs; one the posting states as required blocks
        (job("Python", degree=BACHELOR), have(6), None, "not_required", "not_required"),
        (job(degree="Diploma or degree"), have(0, "diploma?"), None, "not_required", "not_required"),
        (stated("Bachelor's degree required."), None, "hard_degree", "not_required", "unknown"),
        (stated("Minimum qualifications: Bachelor's degree"), have(12, "bachelor?"), "hard_degree",
         "not_required", "met_expected"),
        (stated("Bachelor's degree required."), have(12, "master"), None, "not_required", "met"),
        (stated("Bachelor's degree preferred; Python required."), have(12), None, "not_required", "not_required"),
        (stated("A Bachelor's degree is not required."), have(12), None, "not_required", "not_required"),
        (stated("Bachelor's degree or three years of experience required."), have(36), None,
         "not_required", "met_by_alternative"),
        (stated("Bachelor's degree required.", "Three years of experience or a portfolio."), have(36),
         "hard_degree", "not_required", "missing"),
        (stated("Bachelor's degree or equivalent experience required."), have(36), "hard_degree",
         "not_required", "unknown"),
        (stated("- PhD in statistics or a related field"), have(48, "diploma"), "hard_degree",
         "not_required", "unknown"),
        (stated("- Bachelor's or Master's degree, or equivalent experience"), have(48, "diploma"), None,
         "not_required", "not_required"),
        (stated("A bachelor's and master's degree are required."), have(12, "bachelor"), "hard_degree",
         "not_required", "missing"),
        (job(non_skill_requirements=(NonSkillRequirement(
            kind="degree", line="A bachelor's or master's degree is required."),)), have(12, "bachelor"),
         None, "not_required", "met"),
        # alternatives count only on the line that offers them
        (job(non_skill_requirements=(alt(BACHELOR, "2 years of experience"),)), have(30), None,
         "not_required", "not_required"),
        (job(non_skill_requirements=(alt(BACHELOR, "a portfolio"),)), have(0), None, "not_required", "not_required"),
        (job(non_skill_requirements=(alt(BACHELOR), alt("3 years", kind="experience"))), have(36), None,
         "not_required", "not_required"),
        (job(min_years=2, non_skill_requirements=(alt(BACHELOR, "2 years"),)), have(6, "bachelor"), None,
         "met_by_alternative", "not_required"),
        (job(min_years=3, non_skill_requirements=(alt(BACHELOR, "2 years"),)), have(6, "bachelor"),
         "hard_years", "missing", "not_required"),
        (job(min_years=2, non_skill_requirements=(alt("2 years", "a portfolio", kind="experience"),)),
         have(6), None, "unknown", "not_required"),
        (job(min_years=5, non_skill_requirements=(alt("5 years", kind="experience"), alt(BACHELOR))),
         have(6, "bachelor"), "hard_years", "missing", "not_required"),
    ],
)
def test_skills_years_and_degree(
    model: JobModel, background: CandidateBackground | None, reason: str | None, years: str, degree: str
) -> None:
    result = run(model, background)
    assert (result.route, result.reason) == ("skip" if reason else "proceed", reason)
    assert (result.years.status, result.degree.status) == (years, degree)


def test_a_line_outside_the_stated_ones_is_no_advanced_degree_demand() -> None:
    line = "Master's degree in economics"
    listed_as_extra = stated(line).model_copy(update={"stated_lines": ()})
    assert run(stated(line), have(48, "diploma")).reason == "hard_degree"
    assert run(listed_as_extra, have(48, "diploma")).route == "proceed"


def test_a_skip_says_why_and_keeps_what_was_matched() -> None:
    short = run(job("Python", min_years=5), have(26))
    assert (short.coverage, short.detail) == (0.0, "years 2.2 < required 5")
    assert (short.years.required, short.years.candidate) == (5, 2.2)
    assert [m.label for m in short.matched] == ["Python"]
    skill = run(job(min_years=3, required_skills=(SkillReq(name="SQL", min_years=4),)), have(48))
    assert (skill.reason, skill.detail) == ("hard_years", "too few years: SQL; required groups 0/1")


def test_alternative_skills_count_as_one_group() -> None:  # S28-01
    result = run(GROUPS)
    assert (result.route, result.coverage, result.missing) == ("proceed", 1.0, ())
    assert [m.label for m in result.matched] == ["Azure SQL | MS SQL", "JWT | OAuth | RBAC", "Python"]
    partly = match_job(GROUPS, (lambda q: q.name in ("MS SQL", "Python"), (auth(),)))
    assert partly.coverage == pytest.approx(2 / 3)
    assert [(m.label, m.importance) for m in partly.missing] == [("JWT | OAuth | RBAC", "required")]


def test_ranking_of_unread_postings() -> None:
    unknown = run(job(preferred_skills=("Python",), required_skills=()))
    checked = run(job("Python,SQL,Go"))
    assert (unknown.reason, unknown.coverage, checked.route) == ("no_required_skills", 0.0, "proceed")
    assert rank_key(checked) > rank_key(unknown)
    empty_but_known = run(job(requirements=("No specific technical skills are required.",)))
    assert (empty_but_known.route, empty_but_known.coverage) == ("proceed", 1.0)


@pytest.mark.parametrize(("line", "months", "status"), [
    ("2+ years of experience as a machine learning engineer", 12, "missing"),
    ("2+ years of experience as a machine learning engineer", 30, "met"),
    ("2+ years of experience as a software engineer", 12, "met"),
    ("2+ years of experience with machine learning teams", 12, "met"),
])  # fmt: skip
def test_years_in_a_special_role_are_not_met_by_other_work(line: str, months: int, status: str) -> None:
    held = CandidateBackground(60, (), (("Back-End Developer", 48), ("Co-founder, ML Developer & Researcher", months)))
    found = run(job("python", min_years=2, requirements=(line,)), held)
    assert found.years.status == status
    assert (found.reason == "hard_years") is (status == "missing")
