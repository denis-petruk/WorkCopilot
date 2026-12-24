"""What code answers itself, and the confirmed facts a model gets for everything else."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from job_automation.candidate.domain.models import (
    ApplicationProfile,
    Candidate,
    Education,
    Employment,
    Position,
)
from job_automation.forms.domain.page import FormField
from job_automation.forms.domain.profile_answers import (
    candidate_facts,
    contradicts_the_profile,
    too_many_years,
)
from job_automation.forms.domain.rules import PostingContext
from job_automation.shared.countries import time_zone
from tests.support.forms_rig import _authorization, confirmed_answer
from tests.support.people import AMERICAN, CANADIAN
from tests.support.sample_data import build_candidate, sample_forms_candidate

_TODAY = date(2026, 12, 23)


def _person(*rights: Any) -> Candidate:
    """Four years of work: two in a job, two in an internship that still runs. A diploma, finished in June 2026."""
    jobs = [
        Position(title="Backend Developer", start_date="2021-01", end_date="2023-01", is_current=False),
        Position(title="Developer (Internship)", start_date="2024-12", is_current=True),
    ]
    work = [Employment(company=c, positions=[p]) for c, p in zip(("First Co", "Second Co"), jobs, strict=True)]
    school = Education(institution="Some College", program="Programming", credential="Diploma",
                       start_date="2024-01", end_date="2026-06", end_date_status="completed")  # fmt: skip
    profile = ApplicationProfile(work_authorizations=list(rights) or [_authorization("CA", True, False)])
    return build_candidate(sample_forms_candidate()).model_copy(
        update={"employment": work, "education": [school], "application_profile": profile}
    )


_POSTING = PostingContext("Acme", "CA", _TODAY)


def _ask(label: str, kind: Any = "text", options: tuple[str, ...] = ()) -> str | None:
    field = FormField(id="q", label=label, kind=kind, options=options, required=True)
    return confirmed_answer(field, _person(), _POSTING)


def test_a_signature_is_the_full_name_in_a_text_box_only() -> None:
    info = _person().personal_info
    assert _ask("By typing my name I agree this is my electronic signature") == f"{info.first_name} {info.last_name}"
    assert _ask("I accept the electronic signature terms", "select", ("Yes", "No")) is None
    assert _ask("Electronic signature", "checkbox") is None


def test_a_question_that_only_mentions_a_contact_is_not_answered_with_it() -> None:
    assert _ask("Mobile phone") == _person().personal_info.phone_number
    assert _ask("What is your Legal First Name?") == _person().personal_info.first_name
    assert _ask("Please share a link to the one mobile app you are most proud of.") is None


def test_the_facts_say_what_is_known_and_what_is_not() -> None:
    person = _person()
    facts = "\n".join(candidate_facts(person, _POSTING))
    for line in (
        "Work without internships: 2.0 years", "All work together: 4.0 years", "Can start on 2026-12-23",
        "Current job: Developer (Internship) at Second Co", "Has worked at Acme before: no",
        "Diploma, Programming, Some College, finished 2026-06", "Holds no bachelor's",
        "Today is 2026-12-23",
    ):  # fmt: skip
        assert line in facts
    info = person.personal_info
    assert "work in Canada" not in facts  # code answers that
    for private in (info.last_name, info.email, info.phone_number):
        assert private and private not in facts


def test_a_past_job_at_the_company_is_not_made_up() -> None:
    label = "Have you previously worked at Second Co?"
    assert contradicts_the_profile(label, "Yes", _person(), _POSTING)
    assert not contradicts_the_profile(label, "No", _person(), _POSTING)
    # live: the hiring company was typed as a past employer
    assert contradicts_the_profile("Company name", "ACME", _person(), _POSTING)
    assert not contradicts_the_profile("Company name", "Second Co", _person(), _POSTING)
    assert not contradicts_the_profile("Have you previously worked with Rust?", "Yes", _person(), _POSTING)
    assert not contradicts_the_profile(label, "Yes", _person(), PostingContext("Second Co", "CA", _TODAY))


@pytest.mark.parametrize(("label", "answer", "refused"), [
    ("How many years of machine learning experience do you have?", "7+ years", True),
    ("How many years of machine learning experience do you have?", "1-3 years", False),
    ("How many years of Python experience do you have?", "Less than 5", False),
    ("Do you have 5+ years of experience with Golang?", "Yes", True),
    ("Do you have 5+ years of experience with Golang?", "No", False),
    ("Which year suits you?", "2027", False),
])  # fmt: skip
def test_a_model_may_not_claim_more_years_than_the_career_has(label: str, answer: str, refused: bool) -> None:
    assert too_many_years(label, answer, _person(), _TODAY) is refused


@pytest.mark.parametrize(("person", "options", "answer"), [
    (AMERICAN, ("(US) Texas", "(CAN) Ontario"), "(US) Texas"),
    (CANADIAN, ("(US) Texas", "(CAN) Ontario"), "(CAN) Ontario"),
    (AMERICAN, ("Ontario", "Quebec", "Not in Canada"), None),
])  # fmt: skip
def test_the_home_state_comes_from_the_profile(person: Candidate, options: tuple[str, ...], answer: str | None) -> None:
    # live: a model picked Ontario for a person in Texas
    label = "Which state or province do you currently live in?"
    field = FormField(id="q", label=label, kind="select", options=options, required=True)
    assert confirmed_answer(field, person, _POSTING) == answer


_US = "Example Corp"


@pytest.mark.parametrize(("label", "options", "answer"), [
    ("How did you hear about this job?", (), "The company's careers page on Greenhouse"),
    ("How did you hear about this job?", ("LinkedIn", "Example Corp Website", "Other"), "Example Corp Website"),
    ("How did you first learn about Example Corp as an employer?", ("Indeed", "Careers Site", "Other"), "Careers Site"),
    ("How did you hear about us?", ("LinkedIn", "Greenhouse", "Company website"), "Greenhouse"),
    ("How did you hear about us?", ("LinkedIn job post", "Another job site", "Other"), "Another job site"),
    ("How did you hear about us?", ("University Job Board", "Employee Referral", "Other"), "Other"),
    ("How did you hear about us?", ("LinkedIn", "Indeed", "Employee Referral"), None),  # none of these is true
    ("How did you learn about databases?", (), None),
])  # fmt: skip
def test_the_source_of_the_job_is_where_the_app_found_it(
    label: str, options: tuple[str, ...], answer: str | None
) -> None:
    field = FormField(id="q", label=label, kind="select" if options else "text", options=options, required=True)
    assert confirmed_answer(field, CANADIAN, PostingContext(_US, "CA", _TODAY)) == answer


@pytest.mark.parametrize(("label", "with_linkedin", "without"), [
    ("LinkedIn Profile", "https://www.linkedin.com/in/mina-example", None),  # never another link in its place
    ("LinkedIn Profile (we use it to check who applies)", "https://www.linkedin.com/in/mina-example", None),
    ("Professional Profile (LinkedIn, Github, Website, etc)", "https://github.com/mina-example",
     "https://github.com/mina-example"),
    ("Please provide a link to your GitLab or GitHub profile", "https://github.com/mina-example",
     "https://github.com/mina-example"),
    ("Do you have experience with GitHub?", None, None),
    ("Please share links of any open source projects you own", None, None),
])  # fmt: skip
def test_a_link_goes_only_where_the_form_names_its_kind(
    label: str, with_linkedin: str | None, without: str | None
) -> None:
    assert [confirmed_answer(FormField(id="q", label=label, kind="text", required=True), person, _POSTING)
            for person in (CANADIAN, AMERICAN)] == [with_linkedin, without]  # fmt: skip


@pytest.mark.parametrize(("country", "region", "zone"), [
    ("CA", "ON", "Eastern"), ("CA", "Ontario", "Eastern"), ("US", "TX", "Central"), ("US", "CA", "Pacific"),
    ("US", "TN", ""), ("CA", "", ""), ("DE", "BE", ""),
])  # fmt: skip
def test_the_time_zone_comes_from_the_home_region(country: str, region: str, zone: str) -> None:
    assert time_zone(country, region).partition(" ")[0] == zone
