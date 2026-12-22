"""Python match rule: hard fails or required-skill coverage below 60% skip (S11-08)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from job_automation.candidate.domain.models import WorkAuthorization
from job_automation.jobs.domain.models import JobModel, MatchResult, NonSkillRequirement, SkillReq
from job_automation.jobs.domain.policies import RANK_SCHEMES, CandidateBackground, Qualification, match_job, rank_key


def _Auth(country_code: str, authorized: bool = True, requires_sponsorship: bool | None = None) -> WorkAuthorization:  # noqa: N802
    return WorkAuthorization(
        country_code=country_code,
        authorized=authorized,
        requires_sponsorship=requires_sponsorship,
        confirmed_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


YEARS = {"python": 5, "sql": 2}
# The posting says itself that no skill is needed, so only the other gates decide.
NONE_NEEDED = "No specific skills are required."


def supported(item: Qualification) -> bool:
    held = YEARS.get(item.name.casefold())
    return held is not None and (item.minimum_years is None or Decimal(held) >= item.minimum_years)


def evidence(*auths: WorkAuthorization) -> tuple[Callable[[Qualification], bool], tuple[WorkAuthorization, ...]]:
    return supported, auths


def skills(*names: str) -> tuple[SkillReq, ...]:
    return tuple(SkillReq(name=name) for name in names)


def _sponsored(requires_sponsorship: bool | None) -> WorkAuthorization:
    return _Auth("CA", requires_sponsorship=requires_sponsorship)


_HOME = WorkAuthorization(
    country_code="CA", authorized=True, requires_sponsorship=False, source="resume_default",
    confirmed_at=datetime(2026, 12, 18, tzinfo=UTC),
)
_CA_NO_SPONSOR = JobModel(countries=("CA",), sponsorship="not_offered", requirements=(NONE_NEEDED,))


@pytest.mark.parametrize(
    ("model", "auth", "reason"),
    [  # S11-08, S44B-01, S44B-02
        (JobModel(countries=("US",), sponsorship="not_offered"), _Auth("CA"), "hard_visa"),
        (JobModel(countries=("US",), sponsorship="offered"), _Auth("CA"), "hard_country"),
        (JobModel(countries=("US",)), _Auth("CA"), "hard_country"),
        (JobModel(countries=(" ca",), clearance_required=True), _Auth("CA"), "hard_clearance"),
        (JobModel(required_skills=(SkillReq(name="SQL", min_years=4),)), _Auth("CA"), "hard_years"),
        (JobModel(required_skills=skills("Python", "Go")), _Auth("CA"), "skills_below_60"),
        (_CA_NO_SPONSOR, _sponsored(True), "hard_visa"),
        (_CA_NO_SPONSOR, _sponsored(None), None),
        (_CA_NO_SPONSOR, _sponsored(False), None),
        (_CA_NO_SPONSOR, _HOME, None),
        (JobModel(countries=("US",)), _HOME, "hard_country"),
    ],
)
def test_hard_gates(model: JobModel, auth: WorkAuthorization, reason: str | None) -> None:
    result = match_job(model, evidence(auth))
    assert (result.route, result.reason) == ("skip" if reason else "proceed", reason)


def test_sixty_percent_boundary_proceeds() -> None:  # S11-08
    model = JobModel(required_skills=skills("Python", "SQL", "Go", "Rust", "Java"))
    evidence_ = (lambda q: q.name in ("Python", "SQL", "Go"), ())
    result = match_job(model, evidence_)
    assert (result.route, result.reason, result.coverage) == ("proceed", None, 0.6)


def test_no_readable_required_skills_is_set_aside_after_the_other_gates() -> None:
    background = CandidateBackground(84, ())
    unread = match_job(JobModel(min_years=7, countries=("CA",)), evidence(_Auth("CA")), background)
    assert (unread.route, unread.reason, unread.years.status) == ("skip", "no_required_skills", "met")
    bare = match_job(JobModel(required_skills=skills("Python")), evidence())
    assert bare.route == "proceed"


def _held(*names: str) -> tuple[Callable[[Qualification], bool], tuple[WorkAuthorization, ...]]:
    return (lambda q: q.name in names), ()


def _groups_model() -> JobModel:
    return JobModel(
        required_skills=skills("Azure SQL", "MS SQL", "JWT", "OAuth", "RBAC", "Python"),
        requirements=("Azure SQL, MS SQL, or similar", "JWT, OAuth, or RBAC", "Python"),
    )


def test_any_of_groups_count_once() -> None:  # S28-01
    result = match_job(_groups_model(), _held("MS SQL", "OAuth", "Python"))
    assert (result.route, result.coverage, result.missing) == ("proceed", 1.0, ())
    assert [m.label for m in result.matched] == ["Azure SQL | MS SQL", "JWT | OAuth | RBAC", "Python"]
    assert {m.importance for m in result.matched} == {"required"}


def test_any_of_group_missing_when_no_term_held() -> None:  # S28-01
    result = match_job(_groups_model(), _held("MS SQL", "Python"))
    assert result.route == "proceed"
    assert result.coverage == pytest.approx(2 / 3)
    assert [(m.label, m.importance) for m in result.missing] == [("JWT | OAuth | RBAC", "required")]


def _years(min_years: float, months: int | None, *names: str, req: tuple[SkillReq, ...] = ()) -> MatchResult:
    model = JobModel(min_years=min_years, required_skills=req, requirements=() if req else (NONE_NEEDED,))
    return match_job(model, _held(*names), CandidateBackground(months, ()))


def test_overall_years_below_minimum_skips_hard_years() -> None:  # S28-02, S39-02
    model = JobModel(min_years=5, required_skills=skills("Python"))
    result = match_job(model, _held("Python"), CandidateBackground(26, ()))
    assert (result.route, result.reason, result.coverage) == ("skip", "hard_years", 0.0)
    assert (result.years.required, result.years.candidate, result.years.status) == (5, 2.2, "missing")
    assert [m.label for m in result.matched] == ["Python"]
    assert result.detail == "years 2.2 < required 5"


def test_hard_years_skill_shortfall_when_overall_years_met_detail() -> None:  # S39-02
    model = JobModel(min_years=3, required_skills=(SkillReq(name="SQL", min_years=4),))
    for background in (CandidateBackground(48, ()), None):
        result = match_job(model, evidence(), background)
        assert result.reason == "hard_years"
        assert result.detail == "too few years: SQL; required groups 0/1"


def test_years_checked_before_coverage() -> None:  # S28-02
    model = JobModel(min_years=5, required_skills=skills("Go"))
    result = match_job(model, _held(), CandidateBackground(26, ()))
    assert result.reason == "hard_years"


@pytest.mark.parametrize(
    ("asked", "months", "reason", "status", "candidate"),
    [  # S28-02: strict boundary; undated positions fail closed
        (2, 28, None, "met", 2.3),
        (3, 35, "hard_years", "missing", 2.9),
        (3, 36, None, "met", 3.0),
        (1, None, "hard_years", "missing", None),
    ],
)
def test_overall_years(
    asked: int, months: int | None, reason: str | None, status: str, candidate: float | None
) -> None:
    result = _years(asked, months)
    assert (result.route, result.reason) == ("skip" if reason else "proceed", reason)
    assert (result.years.status, result.years.candidate) == (status, candidate)


def test_years_unknown_without_background() -> None:  # S28-02
    result = match_job(JobModel(min_years=7, requirements=(NONE_NEEDED,)), _held())
    assert (result.route, result.years.status) == ("proceed", "unknown")


def _alt(kind: str, *any_of: str) -> NonSkillRequirement:
    return NonSkillRequirement(kind=kind, line=" or ".join(any_of), any_of=any_of)  # type: ignore[arg-type]


def test_degree_expected_diploma_met_expected() -> None:  # S28-03
    model = JobModel(degree="Diploma or degree in Computer Science", requirements=(NONE_NEEDED,))
    result = match_job(model, _held(), CandidateBackground(0, (("diploma", True),)))
    assert (result.route, result.degree.status) == ("proceed", "met_expected")
    assert result.degree.required == "Diploma or degree in Computer Science"
    done = match_job(model, _held(), CandidateBackground(0, (("bachelor", False),)))
    assert done.degree.status == "met"


@pytest.mark.parametrize(
    ("other", "months", "status"),
    [  # S28-03: years offered beside the degree count; an unverifiable alternative stays unknown
        ("2 years of experience", 30, "met_by_alternative"),
        ("a portfolio", 0, "unknown"),
    ],
)
def test_degree_alternative_on_the_same_line(other: str, months: int, status: str) -> None:
    alternative = _alt("degree", "Bachelor's degree", other)
    model = JobModel(requirements=(NONE_NEEDED,), non_skill_requirements=(alternative,))
    result = match_job(model, _held(), CandidateBackground(months, ()))
    assert (result.route, result.degree.status) == ("proceed", status)


def test_inferred_degree_missing_is_informational() -> None:  # S28-03
    model = JobModel(degree="Bachelor's degree", required_skills=skills("Python"))
    result = match_job(model, _held("Python"), CandidateBackground(6, ()))
    assert (result.route, result.coverage, result.degree.status) == ("proceed", 1.0, "missing")
    assert match_job(JobModel(), _held()).degree.status == "not_required"


def test_degree_alternative_needs_same_line() -> None:  # S28-03 / D9 (RF-3)
    three_years = CandidateBackground(36, ())
    apart = JobModel(
        non_skill_requirements=(_alt("degree", "Bachelor's degree", "Master's degree"), _alt("experience", "3 years"))
    )
    assert match_job(apart, _held(), three_years).degree.status == "missing"
    stray = JobModel(
        non_skill_requirements=(_alt("degree", "Bachelor's degree"), _alt("experience", "a portfolio")),
    )
    assert match_job(stray, _held(), three_years).degree.status == "missing"
    same = JobModel(non_skill_requirements=(_alt("degree", "Bachelor's degree", "3 years"),))
    assert match_job(same, _held(), three_years).degree.status == "met_by_alternative"


def test_years_alternative_honoured_by_degree() -> None:  # S28-03
    alt = _alt("degree", "Bachelor's degree", "2 years of experience")
    model = JobModel(min_years=2, requirements=(NONE_NEEDED,), non_skill_requirements=(alt,))
    result = match_job(model, _held(), CandidateBackground(6, (("bachelor", False),)))
    assert (result.route, result.years.status, result.degree.status) == ("proceed", "met_by_alternative", "met")
    other = JobModel(min_years=3, non_skill_requirements=(alt,))
    assert match_job(other, _held(), CandidateBackground(6, (("bachelor", False),))).reason == "hard_years"
    unver = JobModel(min_years=2, non_skill_requirements=(_alt("experience", "2 years", "a portfolio"),))
    assert match_job(unver, _held(), CandidateBackground(6, ())).years.status == "unknown"


def test_years_alternative_needs_same_line() -> None:  # S28-03 / D7 (R1-2)
    bachelor = CandidateBackground(6, (("bachelor", False),))
    apart = JobModel(
        min_years=5, non_skill_requirements=(_alt("experience", "5 years"), _alt("degree", "Bachelor's degree"))
    )
    assert match_job(apart, _held(), bachelor).reason == "hard_years"
    stray = JobModel(
        min_years=5, non_skill_requirements=(_alt("experience", "5 years"), _alt("experience", "a portfolio"))
    )
    assert match_job(stray, _held(), CandidateBackground(6, ())).reason == "hard_years"


def test_duty_evidence_counts_lines() -> None:  # D18
    model = JobModel(required_skills=skills("Python"), duties=("Write Python services", "Run standups"))
    assert match_job(model, _held("Python")).duty_evidence == (1, 2)


@pytest.mark.parametrize("held", [(), ("Python",), ("MS SQL", "OAuth", "Python")])
def test_matched_never_in_missing(held: tuple[str, ...]) -> None:  # S28-04
    result = match_job(_groups_model(), _held(*held))
    got = {(m.label, m.importance) for m in result.matched}
    assert got.isdisjoint({(m.label, m.importance) for m in result.missing})


def test_match_job_requires_sponsorship_not_offered_skips() -> None:
    model = JobModel(countries=("CA",), sponsorship="not_offered")
    result = match_job(model, evidence(_Auth("CA", requires_sponsorship=True)))
    assert (result.route, result.reason) == ("skip", "hard_visa")


@pytest.mark.parametrize("needs", [None, False])
def test_match_job_sponsorship_none_unchanged(needs: bool | None) -> None:
    model = JobModel(countries=("CA",), sponsorship="not_offered", requirements=(NONE_NEEDED,))
    result = match_job(model, evidence(_Auth("CA", requires_sponsorship=needs)))
    assert (result.route, result.reason) == ("proceed", None)


@pytest.mark.parametrize(
    "source",
    [
        "Bachelor's degree required.",
        "You must possess a Bachelor's degree.",
        "Minimum qualifications: Bachelor's degree",
    ],
)
def test_stated_degree_requirement_blocks_missing_unconfirmed_and_in_progress(source: str) -> None:
    model = JobModel(degree="Bachelor's degree", requirements=(source,), required_skills=skills("Python"))
    for background in (None, CandidateBackground(12, ()), CandidateBackground(12, (("bachelor", True),))):
        result = match_job(model, _held("Python"), background)
        assert (result.route, result.reason) == ("skip", "hard_degree")
    passed = match_job(model, _held("Python"), CandidateBackground(12, (("master", False),)))
    assert (passed.route, passed.degree.status) == ("proceed", "met")


@pytest.mark.parametrize("source", [
    "Bachelor's degree preferred; Python experience required.",
    "A Bachelor's degree is not required.",
    "No Bachelor's degree required.",
    "Bachelor's degree in a relevant field.",
])
def test_preferred_or_ambiguous_degree_stays_informational(source: str) -> None:
    model = JobModel(degree="Bachelor's degree", requirements=(source,), required_skills=skills("Python"))
    result = match_job(model, _held("Python"), CandidateBackground(12, ()))
    assert result.route == "proceed"


def test_degree_alternative_must_be_in_the_same_source_clause() -> None:
    cohort = CandidateBackground(36, ())
    model = JobModel(
        degree="Bachelor's degree",
        requirements=("Bachelor's degree or three years of experience required.", NONE_NEEDED),
    )
    alternative = match_job(model, _held(), cohort)
    assert (alternative.route, alternative.degree.status) == ("proceed", "met_by_alternative")
    unrelated = model.model_copy(update={"requirements": (
        "Bachelor's degree required.", "Three years of experience or a portfolio.",
    )})
    assert match_job(unrelated, _held(), cohort).reason == "hard_degree"
    unconfirmed = model.model_copy(update={"requirements": ("Bachelor's degree or equivalent experience required.",)})
    needs_check = match_job(unconfirmed, _held(), cohort)
    assert (needs_check.route, needs_check.degree.status) == ("skip", "unknown")


def test_unknown_zero_required_groups_do_not_outrank_verified_match() -> None:
    unknown = match_job(JobModel(preferred_skills=("Python",)), _held("Python"))
    checked = match_job(JobModel(required_skills=skills("Python", "SQL", "Go")), _held("Python", "SQL"))
    assert (unknown.reason, unknown.coverage, checked.route) == ("no_required_skills", 0.0, "proceed")
    assert all(rank_key(checked, scheme) > rank_key(unknown, scheme) for scheme in RANK_SCHEMES.values())
    empty_but_known = match_job(JobModel(requirements=("No specific technical skills are required.",)), _held())
    assert (empty_but_known.route, empty_but_known.coverage) == ("proceed", 1.0)


def test_credential_alternatives_do_not_relax_a_combined_degree_requirement() -> None:
    background = CandidateBackground(12, (("bachelor", False),))
    combined = JobModel(requirements=("A bachelor's and master's degree are required.",))
    assert match_job(combined, _held(), background).reason == "hard_degree"

    choice = JobModel(requirements=(NONE_NEEDED,), non_skill_requirements=(
        NonSkillRequirement(kind="degree", line="A bachelor's or master's degree is required."),
    ))
    result = match_job(choice, _held(), background)
    assert (result.route, result.degree.status) == ("proceed", "met")


def test_resume_default_home_country_passes_home_postings_only() -> None:  # S44B-01, S44B-02
    home = WorkAuthorization(
        country_code="CA", authorized=True, requires_sponsorship=False, source="resume_default",
        confirmed_at=datetime(2026, 12, 18, tzinfo=UTC),
    )
    assert match_job(
        JobModel(countries=("CA",), sponsorship="not_offered", requirements=(NONE_NEEDED,)), evidence(home)
    ).route == "proceed"
    result = match_job(JobModel(countries=("US",)), evidence(home))
    assert (result.route, result.reason) == ("skip", "hard_country")


@pytest.mark.parametrize("line", ["- PhD in statistics or a related field", "Master's degree in economics"])
def test_an_advanced_degree_listed_as_a_qualification_is_required(line: str) -> None:
    diploma = CandidateBackground(48, (("diploma", False),))
    model = JobModel(required_skills=skills("Python"), requirements=(line,), stated_lines=(line,))
    assert match_job(model, _held("Python"), diploma).reason == "hard_degree"
    listed_as_extra = model.model_copy(update={"stated_lines": ()})
    assert match_job(listed_as_extra, _held("Python"), diploma).route == "proceed"


def test_a_bachelor_line_without_a_demand_stays_informational() -> None:
    line = "Bachelor's degree in computer science"
    model = JobModel(required_skills=skills("Python"), requirements=(line,), stated_lines=(line,))
    assert match_job(model, _held("Python"), CandidateBackground(48, ())).route == "proceed"


def test_a_line_that_accepts_a_bachelor_or_equivalent_experience_is_no_advanced_degree_demand() -> None:
    line = "- Bachelor's or Master's degree in Computer Science, or equivalent experience"
    model = JobModel(required_skills=skills("Python"), requirements=(line,), stated_lines=(line,))
    assert match_job(model, _held("Python"), CandidateBackground(48, (("diploma", False),))).route == "proceed"
