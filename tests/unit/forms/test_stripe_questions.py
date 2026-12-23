"""The questions of a real form that went wrong: a made-up degree, countries as separate boxes, consents."""

from __future__ import annotations

from typing import Any

import pytest

from job_automation.candidate.domain.models import Education, Location
from job_automation.candidate.domain.privacy import resume_heading
from job_automation.forms.domain.fill import is_consent_choice, may_ask, still_empty
from job_automation.forms.domain.page import FormField
from job_automation.forms.domain.pay import top_of_range
from job_automation.forms.domain.profile_answers import PostingContext, confirmed_answer, page_answers
from tests.support.forms_rig import _KNOWN, _form, _Rig, _select, _sync
from tests.support.html_page import HtmlPage
from tests.support.sample_data import build_candidate, make_pair, sample_forms_candidate

_DEGREES = ("Associate's Degree", "Bachelor's Degree", "High School", "Master's Degree", "Other")
_IN_CANADA = PostingContext("Stripe", "CA", "Greenhouse")
_AUTHORIZED = "Are you authorized to work in the location(s) you selected in your previous response?"
_SPONSOR = ("Will you require Stripe to sponsor you for a work permit now or in the future for the location(s) you "
            "selected in in your previous response?")  # fmt: skip


def _candidate(*, program: str = "Computer Programming", credential: str | None = "Advanced Diploma") -> Any:
    school = Education(education_id="e1", institution="Niagara College", program=program, credential=credential)
    return build_candidate(sample_forms_candidate()).model_copy(update={"education": [school]})


def _ask(label: str, options: tuple[str, ...] = (), candidate: Any = None) -> str | None:
    field = FormField(id="q", label=label, kind="select" if options else "text", options=options, required=True)
    return confirmed_answer(field, candidate or _candidate(), _IN_CANADA)


_OFFICES = ("Menlo Park, CA", "New York, NY", "Toronto, Canada")
_NEVER = "I have never worked at Stripe"
_WORKED = ("I currently work at Stripe as a full-time employee or intern",
           "I currently work at Stripe in a contractor role",
           "I have previously worked at Stripe in a contractor role", _NEVER)  # fmt: skip
_TIES = "Do you have: a) any Personal/Familial Relationships (current employees); b) any Outside Business Activities?"
_OFFICIAL = "A government official performs a public function. a) Have you held such a position in the last 5 years?"


@pytest.mark.parametrize(("label", "options", "expected"), [
    ("Have you ever worked for Stripe as an employee, intern or contractor? Note that false answers disqualify.",
     _WORKED, _NEVER),
    (_TIES, ("Yes", "No"), "No"), (_OFFICIAL, ("Yes", "No"), "No"),
    ("Have you or a relative ever been employed by Stripe?", ("Yes", "No"), "No"),
    ("Are you a current or former Stripe employee?", ("Yes", "No"), "No"),
    ("Do you currently work for or have you ever worked for a U.S. government entity?",
     ("Yes, I do", "No, I have never."), "No, I have never."),
    ("Do you confirm that you have no conflict of interest?", ("Yes", "No"), None),
    (_TIES, (), None),  # nothing is written in the owner's name
    ("Have you ever been convicted of a crime?", ("Yes", "No"), None),
])  # fmt: skip
def test_a_tie_the_resume_does_not_name_is_no(label: str, options: tuple[str, ...], expected: str | None) -> None:
    assert _ask(label, options) == expected


def test_ties_are_no_even_at_a_company_on_the_resume_unless_that_would_deny_the_job() -> None:
    candidate = _candidate()
    held = candidate.employment[0].model_copy(update={"company": "Stripe"})
    candidate = candidate.model_copy(update={"employment": [held]})
    assert _ask(_TIES, ("Yes", "No"), candidate) == "No"
    assert _ask("Have you or a relative ever been employed by Stripe?", ("Yes", "No"), candidate) is None


@pytest.mark.parametrize(("label", "home"), [
    ("What is your preferred office location?", "Toronto, ON, CA"),
    ("What time zone do you most commonly work in?", "Toronto, ON, CA"),
    ("Do you currently live in, or plan to relocate to, the specified location?", "Toronto, ON, CA"),
    ("Which team would you like to join?", ""),
])  # fmt: skip
@_sync
async def test_the_model_learns_the_home_city_only_for_a_question_about_a_place(
    tmp_path: Any, label: str, home: str
) -> None:
    rig = _Rig(tmp_path, answers={"o": "Toronto, Canada"})
    info = rig.candidate.personal_info.model_copy(update={
        "location": Location(city="Toronto", region="ON", country="CA"),
    })  # fmt: skip
    rig.candidate = rig.candidate.model_copy(update={"personal_info": info})
    page = HtmlPage([_form(*_KNOWN, _select("o", label, _OFFICES, blank=""), final=True)])
    assert await rig.fill(page) == () and page.values["o"] == "Toronto, Canada"
    (request,) = rig.writer.requests
    assert request.home == home and not request.hard  # a choice from a list is the fast model's


_TALENT = ("Select ‘Yes’ to join Acme’s Talent Community and receive newsletters to help you stay up to date on "
           "career-related news, events and opportunities at Acme.")  # fmt: skip
_COMMUTE = "Will you be able to regularly commute and work in an office in job posting location?"


@pytest.mark.parametrize(("label", "place", "expected"), [
    (_TALENT, "", "Yes"), (_COMMUTE, "Toronto", "Yes"), (_COMMUTE, "Toronto, ON; New York", "Yes"),
    (_COMMUTE, "Vancouver", None), (_COMMUTE, "", None),
    ("Are you comfortable working in the office 3 days a week?", "Toronto", "Yes"),
    ("Are you able to commute to our Toronto office?", "Toronto", "Yes"),
    ("Are you able to commute to our Boston office?", "Toronto", None),
    ("Are you willing to relocate or commute?", "Toronto", None),
    ("Do you need an accommodation to work on-site?", "Toronto", None),
    ("Are you legally authorized to work on-site in Boston?", "Toronto", None),
])  # fmt: skip
def test_company_news_and_an_office_at_home_are_yes(label: str, place: str, expected: str | None) -> None:
    candidate = _candidate()
    info = candidate.personal_info.model_copy(update={"location": Location(city="Toronto", region="ON", country="CA")})
    candidate = candidate.model_copy(update={"personal_info": info})
    field = FormField(id="q", label=label, kind="select", options=("Yes", "No"))  # the form may not require it
    assert confirmed_answer(field, candidate, PostingContext("Acme", "CA", "Greenhouse", place)) == expected


@_sync
async def test_an_answer_the_resume_does_not_state_is_shown_to_the_owner(tmp_path: Any) -> None:
    rig, told = _Rig(tmp_path), list[tuple[str, str]]()
    pair = make_pair(rig.job.job_id)
    page = HtmlPage([_form(*_KNOWN, _select("t", _TIES, ("Yes", "No"), blank=""), final=True)])
    await rig.service.fill(page, rig.job, pair, rig.candidate, resume="resume.pdf", letter="letter.pdf",
                           tell=lambda asked, given: told.append((asked, given)))  # fmt: skip
    assert page.values["t"] == "No" and told == [(_TIES, "No")]


@pytest.mark.parametrize(("credential", "expected"), [
    ("Advanced Diploma", "Other"), ("Bachelor of Science", "Bachelor's Degree"), ("BSc", "Bachelor's Degree"),
    ("Master of Engineering", "Master's Degree"), ("Secondary Education", "High School"),
])  # fmt: skip
def test_the_degree_is_the_one_held_and_never_a_higher_one(credential: str, expected: str) -> None:
    assert _ask("Degree *", _DEGREES, _candidate(credential=credential)) == expected


def test_a_school_is_named_even_when_the_part_of_the_list_shown_lacks_it() -> None:
    assert _ask("School *", ("Aalto University", "Abilene Christian University")) == "Niagara College"


@_sync
async def test_without_education_in_the_profile_no_school_or_degree_is_made_up(tmp_path: Any) -> None:
    rig = _Rig(tmp_path, answers={"s": "Aalto University", "d": "Bachelor's Degree"})
    rig.candidate = rig.candidate.model_copy(update={"education": []})
    page = HtmlPage([_form(
        *_KNOWN, _select("s", "School", ("Aalto University",), blank=""), _select("d", "Degree", _DEGREES, blank=""),
        final=True,
    )])  # fmt: skip
    assert await rig.fill(page) == ("School", "Degree") and rig.writer.requests == []


def test_a_list_that_may_be_cut_is_never_the_models_to_pick_from() -> None:
    cut = tuple(f"Team {n}" for n in range(100))
    assert not may_ask(FormField(id="q", label="Which team?", kind="select", options=cut, required=True))


def test_the_countries_to_work_in_and_the_rights_there_come_from_the_profile() -> None:
    label = "Please select the country or countries you anticipate working in for the role in which you are applying."
    boxes = tuple(
        FormField(id=name, label=f"{label} * — {name}", kind="checkbox", group="c[]", value="false", required=True)
        for name in ("Australia", "Canada", "US")
    )
    picked = page_answers(boxes, _candidate(), _IN_CANADA)
    assert picked == {"Australia": None, "Canada": "true", "US": None}
    assert (_ask(_AUTHORIZED, ("Yes", "No")), _ask(_SPONSOR, ("Yes", "No"))) == ("Yes", "No")


@pytest.mark.parametrize(("label", "expected"), [
    ("Current Company", "company"), ("Who is your current or previous employer?", "company"),
    ("What is your current or previous job title?", "title"), ("Does your current employer know?", None),
])  # fmt: skip
def test_the_current_job_is_read_from_the_profile(label: str, expected: str | None) -> None:
    candidate = _candidate()
    first = candidate.employment[0]
    job = first.positions[0].model_copy(update={"is_current": True, "end_date": None})
    candidate = candidate.model_copy(update={"employment": [first.model_copy(update={"positions": [job]})]})
    assert _ask(label, (), candidate) == {"company": first.company, "title": job.title, None: None}[expected]


@pytest.mark.parametrize(("label", "options", "asked"), [
    ("Do you opt-in to receive WhatsApp messages from Stripe Recruiting?", ("Yes", "No"), True),
    ("Please confirm if you consent to BrightHire being enabled for this interview", ("Yes", "No"), True),
    ("I certify that everything here is true and agree to the terms", ("Yes", "No"), False),
    ("Do you consent to a background check?", ("Yes", "No"), False),
    ("Do you consent to us keeping your data?", (), False),
])  # fmt: skip
def test_the_model_picks_optional_consents_but_signs_nothing(label: str, options: tuple[str, ...], asked: bool) -> None:
    field = FormField(id="q", label=label, kind="select" if options else "text", options=options, required=True)
    assert is_consent_choice(field) is asked and may_ask(field) is asked


@pytest.mark.parametrize(("line", "label"), [
    ("Education & certifications", "Education"), ("Education and Training", "Education"),
    ("Education was good and useful to me", None), ("Research & development", None),
])  # fmt: skip
def test_a_joined_heading_opens_its_first_section(line: str, label: str | None) -> None:
    found = resume_heading(line)
    assert (found["label"] if found else None) == label


def test_the_nameless_input_behind_a_list_is_nobodys_question() -> None:
    shim = FormField(id="x", label="", required=True)
    assert not may_ask(shim) and still_empty((shim,), {}) == ()


_WHERE = "What is your current location? Please note we are unable to hire candidates based in Quebec at this time."
_COUNTRIES = ("United States", "Canada (outside of Quebec)")


@pytest.mark.parametrize(("label", "options", "region", "expected"), [
    (_WHERE, _COUNTRIES, "ON", "Canada (outside of Quebec)"),
    (_WHERE, _COUNTRIES, "Ontario", "Canada (outside of Quebec)"),
    (_WHERE, _COUNTRIES, "QC", None), (_WHERE, _COUNTRIES, "Quebec", None), (_WHERE, _COUNTRIES, None, None),
    ("Where are you currently based?", ("USA", "Canada"), "ON", "Canada"),
    ("Where are you currently based?", ("USA", "Vancouver, Canada"), "ON", None),
    ("Where are you currently based?", ("USA", "Germany"), "ON", None),
])  # fmt: skip
def test_where_the_owner_lives_is_never_guessed(
    label: str, options: tuple[str, ...], region: str | None, expected: str | None
) -> None:
    candidate = _candidate()
    home = Location(city="Toronto", region=region, country="CA")
    info = candidate.personal_info.model_copy(update={"location": home})
    field = FormField(id="q", label=label, kind="select", options=options, required=True)
    given = confirmed_answer(field, candidate.model_copy(update={"personal_info": info}),
                             PostingContext("Acme", "CA", "Greenhouse"))  # fmt: skip
    assert given == expected and not may_ask(field)


@pytest.mark.parametrize("label", [
    "Address Line 1", "Mailing address",
    "We require an in-person I-9 employment verification. Will you be able to do it?",
])  # fmt: skip
def test_an_address_and_a_us_work_check_never_reach_the_model(label: str) -> None:
    assert not may_ask(FormField(id="q", label=label, kind="text", required=True))


@pytest.mark.parametrize(("label", "expected"), [
    ("How did you hear about this job?", "Greenhouse"),
    ("Before applying, how did you first hear about Acme?", "Greenhouse"),
    ("Tell us about your experience with graphics and what you are excited to learn about rendering.", None),
    ("Tell us how you learn about new technologies.", None),
    ("Postal/Zip Code", "M5V 1A1"), ("What is the zip code of your primary residence?", "M5V 1A1"),
    ("Address Line 1", "1 Example Street"), ("Address Line 2", "12"),
])  # fmt: skip
def test_the_job_site_and_the_address_go_only_where_they_are_asked_for(label: str, expected: str | None) -> None:
    candidate = _candidate()
    home = Location(street="1 Example Street", unit="12", city="Toronto", region="ON", postal_code="M5V 1A1",
                    country="CA")  # fmt: skip
    info = candidate.personal_info.model_copy(update={"location": home})
    field = FormField(id="q", label=label, kind="textarea" if "Tell" in label else "text", required=True)
    assert confirmed_answer(field, candidate.model_copy(update={"personal_info": info}),
                            PostingContext("Acme", "CA", "Greenhouse")) == expected  # fmt: skip


def test_an_alumni_board_is_not_where_the_job_was_found() -> None:
    options = ("School Alumni Job Board or LinkedIn Group", "Company website", "Other")
    assert _ask("How did you hear about this opportunity?", options) == "Other"


_LIVE = ("Yes, I live in the country for which I am applying.", "No, but I am willing to relocate.",
         "No, and I am not willing to relocate.")  # fmt: skip


@pytest.mark.parametrize(("label", "country", "options", "expected"), [
    ("Are you located in or willing to relocate to the country for which you are applying?*", "CA", _LIVE, _LIVE[0]),
    ("Are you located in or willing to relocate to the country for which you are applying?*", "US", _LIVE, None),
    ("Are you located in or willing to relocate to Canada?", None, _LIVE, _LIVE[0]),
    ("I confirm that I reside in Canada.", "CA", ("Yes", "No"), "Yes"),
    ("Are you located in the United States?", "CA", ("Yes", "No"), None),
    ("Are you located in Canada and willing to travel?", "CA", ("Yes", "No"), None),
    ("Were you born in Canada?", "CA", ("Yes", "No"), None),
])  # fmt: skip
def test_living_in_the_country_of_the_job_is_answered_from_the_profile(
    label: str, country: str | None, options: tuple[str, ...], expected: str | None
) -> None:
    candidate = _candidate()
    info = candidate.personal_info.model_copy(update={
        "location": Location(city="Toronto", region="ON", country="Canada"),
    })  # fmt: skip
    field = FormField(id="q", label=label, kind="select", options=options, required=True)
    given = confirmed_answer(field, candidate.model_copy(update={"personal_info": info}),
                             PostingContext("Acme", country, "Greenhouse"))  # fmt: skip
    assert given == expected


_YN = ("Yes", "No")
_STATUS = ("I am authorized to work for any employer in the country in which this position is based.",
           "I require/will require Acme's sponsorship to obtain work authorization.")  # fmt: skip
_MOVE = ("I am willing to relocate before starting employment.",

    "I already reside within commutable distance to Toronto and am able to work at an On-site Office.")  # fmt: skip


@pytest.mark.parametrize(("label", "kind", "options", "expected"), [
    ('I have read and understand Acme\'s "Candidate Privacy Policy" and "AI Guidelines".', "select", ("Yes",),
     "Yes"),
    ("Please review and acknowledge Acme's Applicant Privacy Notice", "select", ("I acknowledge",), "I acknowledge"),
    ("I understand that this application signals my willingness to be contacted for contract work.", "select", _YN,
     "Yes"),
    ("Please review and acknowledge Acme's Arbitration Agreement and Privacy Policy", "select", ("I acknowledge",),
     None),
    ("I certify that my answers are accurate and I have read the Privacy Policy", "select", _YN, None),
    ("I agree to a background check under the Privacy Policy", "select", _YN, None),
    ("How would you improve a privacy policy?", "select", _YN, None),
    ("Do you currently, or have you previously, worked at Parent Bank or a company it bought?", "select", _YN, "No"),
    ("Do you currently, or have you previously, worked at Harbor Tools?", "select", _YN, None),
    ("Have you previously worked with Kubernetes?", "select", _YN, None),
    ("Will you now or in the future require sponsorship for a visa to remain in your current location?", "select",
     ("No", "Yes, EU Blue Card"), "No"),
    ("Work Authorization", "select", _STATUS, _STATUS[0]),
    ("If you do not live near the office, are you open to relocating?", "select", _MOVE, _MOVE[1]),
    ("From where do you intend to work? Employees must be based in Canada", "text", (), "Toronto, ON, Canada"),
])  # fmt: skip
def test_what_the_owner_wants_filled_and_what_still_waits_for_them(
    label: str, kind: str, options: tuple[str, ...], expected: str | None
) -> None:
    candidate = _candidate()
    info = candidate.personal_info.model_copy(update={
        "location": Location(city="Toronto", region="ON", country="Canada"),
    })  # fmt: skip
    field = FormField.model_validate({"id": "q", "label": label, "kind": kind, "options": options, "required": True})
    given = confirmed_answer(field, candidate.model_copy(update={"personal_info": info}),
                             PostingContext("Acme", "CA", "Greenhouse"))  # fmt: skip
    assert given == expected


def test_a_long_essay_question_goes_to_the_model_but_long_terms_do_not() -> None:
    essay = "Tell us about your experience with graphics. " + "What have you built and which tools did you use? " * 5
    terms = "These are the terms of this application and of the process that follows it. " * 4
    assert may_ask(FormField(id="q", label=essay, kind="textarea", required=True))
    assert not may_ask(FormField(id="q", label=terms, kind="textarea", required=True))


def test_restrictions_from_an_earlier_employer_are_not_guessed_by_the_model() -> None:
    label = "Are you subject to any employment agreements and/or post-employment restrictions?"
    assert not may_ask(FormField(id="q", label=label, kind="select", options=_YN, required=True))


def test_a_policy_box_is_ticked_and_a_statement_box_is_nobodys_but_the_owners() -> None:
    def box(label: str) -> FormField:
        return FormField(id="b", label=label, kind="checkbox", group="q[]", value="false", required=True)

    posting = PostingContext("Acme", "CA", "Greenhouse")
    policy = box("Applicant Privacy Policy (Global) * — Acknowledge/Confirm")
    assert page_answers((policy,), _candidate(), posting) == {"b": "true"}
    for label in ("Arbitration Agreement — Acknowledge/Confirm", "Applicant statement — I certify that this is true"):
        assert page_answers((box(label),), _candidate(), posting) == {"b": None} and not may_ask(box(label))


def test_a_former_employee_of_another_company_and_a_long_pay_question() -> None:
    assert _ask("Are you a current or former employee of Parent Bank?", _YN) == "No"
    assert _ask("Are you a current or former employee of Harbor Tools?", _YN) is None
    label = "Many factors go into a range, including but not limited to location. What is your salary expectation?"
    offered = top_of_range(
        "The range for this position, including commission and/or bonuses is $170,000 - $190,000 CAD.", "CA"
    )
    posting = PostingContext("Acme", "CA", "Greenhouse", pay=offered)
    field = FormField(id="q", label=label, kind="text", required=True)
    assert "190,000" in (confirmed_answer(field, _candidate(), posting) or "")
    assert top_of_range("Bonus: $170,000 - $190,000 CAD.", "CA") == ""


def test_rating_myself_in_listed_areas_is_a_question_for_the_model() -> None:
    label = "Please rate your proficiency (Beginner / Expert): * " + "Python and PyTorch : Big data : Statistics : " * 6
    assert may_ask(FormField(id="q", label=label, kind="textarea", required=True))
