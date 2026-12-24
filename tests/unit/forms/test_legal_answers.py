"""The right to work: the model answers from the owner's confirmed facts, and code refuses what they do not bear out."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from job_automation.candidate.domain.models import ApplicationProfile, Candidate, Location
from job_automation.forms.domain.fill import is_eeo, is_legal_fact, is_sensitive, may_ask
from job_automation.forms.domain.page import FormField
from job_automation.forms.domain.profile_answers import (
    PostingContext,
    candidate_facts,
    confirmed_answer,
    confirmed_rights,
    contradicts_the_profile,
)
from tests.support.forms_rig import _authorization, _form, _Rig, _select, _sync, _values
from tests.support.html_page import HtmlPage
from tests.support.sample_data import build_candidate, sample_forms_candidate

_YN = ("Yes", "No")
AUTH, SPONSOR, WITHOUT, OWNER = "authorization", "sponsorship", "without_sponsorship", None

_CASES = [
    ("Are you legally authorized to work in Canada?", AUTH),
    ("Are you legally authorized to work in Canada? *", AUTH),
    ("Are you legally authorised to work in the United Kingdom?", AUTH),
    ("Are you authorized to work in the United States?", AUTH),
    ("Are you authorized to work lawfully in the U.S.?", AUTH),
    ("Are you currently legally authorized to work in Canada?", AUTH),
    ("Are you eligible to work in Canada?", AUTH),
    ("Are you legally eligible to work in Canada? (Yes/No)", AUTH),
    ("Are you legally entitled to work in Canada?", AUTH),
    ("Are you legally able to work in Canada?", AUTH),
    ("Are you legally permitted to work in the US?", AUTH),
    ("Do you have the right to work in the UK?", AUTH),
    ("Do you have the legal right to work in Canada?", AUTH),
    ("Do you currently have authorization to work in Canada?", AUTH),
    ("Can you legally work in Canada?", AUTH),
    ("Legally authorized to work in Canada?", AUTH),
    ("Are you legally authorized to work in the country in which this position is located?", AUTH),
    ("Are you legally authorized to work?", AUTH),
    ("Do you have the unrestricted right to work in the country where this role is located?*", WITHOUT),
    ("Do you have unrestricted authorization to work in Canada?", WITHOUT),
    ("Do you need, or will you need in the future, any immigration-related support or sponsorship from the Company in "
     "order to begin or continue employment with the Company? This includes support (such as J-1), visa sponsorship "
     "for employment (H-1B, or TN), and any EAD holders that will need longer term authorization. (required)",
     OWNER),
    ("Do you need any immigration-related support or sponsorship? This includes visas. Are you a citizen?", OWNER),
    ("Will you now or in the future require sponsorship for an employment visa?", SPONSOR),
    ("Will you now, or in the future, require sponsorship for employment visa status (e.g., H-1B visa status)?",
     SPONSOR),
    ("Will you now or in the future require visa sponsorship?", SPONSOR),
    ("Do you now or will you in the future require sponsorship to work in the United States?", SPONSOR),
    ("Do you currently or will you in the future require visa sponsorship?", SPONSOR),
    ("Will you require visa sponsorship to work in Canada?", SPONSOR),
    ("Will you, now or in the future, require employer sponsorship to work in Canada?", SPONSOR),
    ("Do you require sponsorship?", SPONSOR),
    ("Do you need visa sponsorship to work in Canada?", SPONSOR),
    ("Will you require sponsorship in the future?", SPONSOR),
    ("Would you require immigration sponsorship?", SPONSOR),
    ("Do you require sponsorship for employment in Canada?", SPONSOR),
    ("Will you require sponsorship for a work permit?", SPONSOR),
    ("Will you require visa sponsorship to maintain work authorization in Canada?", SPONSOR),
    ("Sponsorship requirement for employment in the US", SPONSOR),
    ("Are you legally authorized to work in the country of this role?", AUTH),
    ("Are you legally authorized to work in Canada without sponsorship?", WITHOUT),
    ("Are you authorized to work in the United States without the need for sponsorship?", WITHOUT),
    ("Can you work in Canada without visa sponsorship?", WITHOUT),
    ("Are you eligible to work in Canada without requiring sponsorship now or in the future?", WITHOUT),
    ("Are you authorized to work in the city/country where this position is located?", AUTH),
    ("Are you currently eligible to work in the country(s) where the job is posted?", AUTH),
    ("Do you have the right to work in the country for which you are applying?", AUTH),
    ("Are you legally authorized to work in the country you are applying to?", AUTH),
    ("Are you authorized to work in the country in which you are applying for a position?", AUTH),
    ("Do you have the legal right to work in the country where you are applying to work?", AUTH),
    ("Are you authorized to work in the stated location of this role?", AUTH),
    ("Will you now or in the future require sponsorship to work in the country where you are applying?", SPONSOR),
    ("Do you now, or will you in the future, require sponsorship for employment authorization in order to legally "
     "work in the location associated with this job posting?", SPONSOR),
    ("Do you now or in the future require immigration sponsorship for work authorization to work in this location?",
     SPONSOR),
    ("Will you require company sponsorship to retain or extend your work authorization in Canada?", SPONSOR),
    ("Will you require sponsorship? (This information will not be used to judge your application.)", SPONSOR),
    ("Are you authorized to work in the country where this role is located without restriction?", WITHOUT),
    ("Are you authorized to work in the country listed for this role for any employer?", WITHOUT),
    ("Are you authorized to work lawfully in Canada for any employer?", WITHOUT),
    ("Are you eligible to work in this location (without sponsorship)?", WITHOUT),
    ("Are you legally authorized to work in the country you reside?", AUTH),
    ("Are you legally authorized to work in the country the job you are applying for is primarily located?", AUTH),
    ("Are you currently legally authorized to work in the country in which this job is based (e.g. you are a citizen, "
     "you have a visa, etc.)?", AUTH),
    ("Do you now, or will you ever, require employment sponsorship to work in the country where this job is located?",
     SPONSOR),
    ("Will you now, or in the future, require sponsorship (i.e. H-1B visa, etc.) to legally work in the U.S.?",
     SPONSOR),
    ("Will you require our assistance with work authorization now or in the future?", SPONSOR),
    ("Will you now or in the future require employer sponsorship or other employer assistance to obtain, extend, or "
     "maintain authorization to work in the country in which you are applying for a position?", SPONSOR),
    ("Will you now or in the future require <us> to commence (“sponsor”) an immigration case in order to employ you?",
     SPONSOR),
    ("Do you now or will you in the future require <us> to sponsor you for authorization to work in the country the "
     "job you are applying for is primarily located?", SPONSOR),
    ("Are you legally authorized to work in the country where you are applying (Canada or US)?", AUTH),
    ("If you are not authorized to work in this location, what sponsorship would you require?", OWNER),
    ("Will you require sponsorship for a visa to remain in your current location?", SPONSOR),
    ("We cannot sponsor anyone. Will you require sponsorship to work in Canada?", SPONSOR),
    ("Is there anything that would legally prevent you from working in Canada?", OWNER),
    ("Are you legally restricted from working for a competitor in Canada?", OWNER),
    ("Do you have any restrictions on your right to work in Canada?", OWNER),
    ("Are you not authorized to work in Canada?", OWNER),
    ("Do you currently hold a valid Canadian work visa?", OWNER),
    ("Do you hold a valid work permit?", OWNER),
    ("Are you on a visa?", OWNER),
    ("Is your work authorization time-limited in Canada?", OWNER),
    ("Are you currently working on a visa in Canada?", OWNER),
    ("Do you need a work permit to work in Canada?", OWNER),
    ("Do you require a work permit?", OWNER),
    ("Do you legally reside in Canada?", OWNER),
    ("Can you work in Canada without restriction?", WITHOUT),
    ("Are you legally able to drive in Canada?", OWNER),
    ("Is your right to work subject to any conditions?", OWNER),
    ("Does your work permit expire within 12 months?", OWNER),
    ("Work permit expiry date", OWNER),
    ("Work authorization", AUTH),
    ("What is your work authorization status in Canada?", OWNER),
    ("Have you previously been sponsored for a visa?", OWNER),
    ("Do you have unrestricted right to work in Canada, or do you need sponsorship?", OWNER),
    ("Are you legally authorized to work in Canada and will you require sponsorship?", OWNER),
    ("Are you a permanent resident or otherwise legally entitled to work?", OWNER),
    ("Are you legally authorized to work in the US for any employer?", WITHOUT),
    ("Are you authorized to work in Canada or the United States?", AUTH),
    ("Are you currently employed by a visa sponsor?", OWNER),
    ("Have you ever been refused a visa?", OWNER),
    ("Please list your visa type", OWNER),
    ("Are you related to a sponsor of the company?", OWNER),
    ("Do you have legally binding obligations to your current employer?", OWNER),
    ("Have you led executive sponsor relationships?", OWNER),
    ("Does your current employer sponsor your visa?", OWNER),
    ("Will you not require sponsorship?", OWNER),
    ("I am legally authorized to work in Canada.", AUTH),
]


def _with(*entries: Any) -> Candidate:
    facts = ApplicationProfile(work_authorizations=list(entries))
    return build_candidate(sample_forms_candidate()).model_copy(update={"application_profile": facts})


def _candidate(requires_sponsorship: bool | None) -> Candidate:
    return _with(*(_authorization(code, True, requires_sponsorship) for code in ("CA", "US", "GB")))


def _allowed(
    label: str, candidate: Candidate, posting: PostingContext, options: tuple[str, ...] = _YN, *others: str
) -> list[str]:
    """What a model could get typed as the answer, whatever it says."""
    field = FormField(id="f", label=label, kind="select", options=options, required=True)
    page = [field, *(FormField(id=other, label=other, kind="select", options=_YN) for other in others)]
    assert confirmed_answer(field, candidate, posting) is None  # code never answers it itself
    if not may_ask(field) or (is_legal_fact(label) and not confirmed_rights(label, candidate, posting, page)):
        return []
    return [option for option in options if not contradicts_the_profile(label, option, candidate, posting, page)]


@pytest.mark.parametrize(("label", "kind"), _CASES)
def test_only_the_true_answer_can_be_typed_and_a_twisted_question_is_the_owners(label: str, kind: str | None) -> None:
    for sponsorship in (False, True):
        true = {AUTH: True, SPONSOR: sponsorship, WITHOUT: not sponsorship}.get(kind or "")
        wanted = [] if kind is OWNER else ["Yes" if true else "No"]
        assert _allowed(label, _candidate(sponsorship), PostingContext("X", "CA")) == wanted


@pytest.mark.parametrize("label", [
    "Are you authorized to work in the US?", "Will you require sponsorship to work in the US?",
    "Do you require sponsorship?", "Are you legally authorized to work in this country?",
    "Are you authorized to work in Canada or the United States?", "Are you authorized to work here (CA)?",
])  # fmt: skip
def test_country_without_a_confirmed_entry_is_left_to_the_user(label: str) -> None:
    assert _allowed(label, _with(_authorization("CA", True, False)), PostingContext("Acme", "US")) == []


def test_the_home_country_is_meant_when_the_form_asks_about_where_you_live() -> None:
    person = _with(_authorization("CA", True, False))
    info = person.personal_info.model_copy(update={"location": Location(city="Toronto", country="Canada")})
    person = person.model_copy(update={"personal_info": info})
    label = "Do you require visa sponsorship to work in your country of residence?"
    assert _allowed(label, person, PostingContext("Acme", "DE")) == ["No"]


def test_unset_sponsorship_is_never_answered() -> None:
    for allowed in (True, False):
        person = _with(_authorization("CA", allowed))
        for label in ("Will you require sponsorship to work in Canada?", "Will you require sponsorship?"):
            assert _allowed(label, person, PostingContext("Acme", "CA")) == []


def test_a_right_the_resume_only_suggests_is_not_confirmed() -> None:
    guess = _with(_authorization("CA", True, False, source="resume_default"))
    posting = PostingContext("Acme", "CA")
    assert _allowed("Are you legally authorized to work in Canada?", guess, posting) == []
    assert not any("Right to work in Canada" in line for line in candidate_facts(guess, posting))


@pytest.mark.parametrize(("authorized", "sponsorship", "answers"), [
    (True, False, ["Yes"]), (True, True, ["No"]), (False, False, ["No"]), (True, None, []),
])  # fmt: skip
def test_authorized_without_sponsorship_combines_both_facts(
    authorized: bool, sponsorship: bool | None, answers: list[str]
) -> None:
    person = _with(_authorization("CA", authorized, sponsorship))
    for label in (
        "Are you legally authorized to work in Canada without sponsorship?",
        "Are you legally authorized to work without requiring sponsorship?",
        "Do you have the unrestricted right to work in the country where this role is located?",
    ):
        assert _allowed(label, person, PostingContext("Acme", "CA")) == answers


@pytest.mark.parametrize("label", [
    "Are you a US citizen?", "Citizenship status", "What is your age group?", "What is your age?", "Religion",
    "Religious affiliation", "Marital status", "Arbitration agreement", "National Insurance number",
    "Tax identification number", "Tax ID", "Work authorization status", "Immigration status",
    "Do you have work authorization in the US?", "I have read the privacy notice", "I certify the information is true",
    "I certify that the information provided is true and complete", "I authorise a background check",
    "I authorize Example Corp to run a background check", "Do you identify as transgender?",
])  # fmt: skip
def test_what_binds_the_owner_or_only_the_owner_knows_is_sensitive(label: str) -> None:
    assert is_sensitive(label)


@pytest.mark.parametrize("label", [
    "Why us?", "Programming languages", "How did you hear about us?", "Message to the hiring team",
    "Describe your experience with data management", "Please state why you want to join", "State/Province",
    "Which state do you live in?", "Do you have any certifications?", "Are you willing to relocate?",
    "Describe a project you built", "Tell us about your background", "Notice period (days)", "Website",
    "Describe your experience as a citizen developer", "What page did you see this on?",
])  # fmt: skip
def test_ordinary_labels_stay_non_sensitive(label: str) -> None:
    assert not is_sensitive(label)


def test_pay_and_statements_are_not_answered_from_the_profile() -> None:
    person = build_candidate(sample_forms_candidate())
    for label in ("Please state your salary expectations", "Desired salary in this region",
                  "Please state why you want to join", "I have read the privacy notice",
                  "Notice period (days)"):  # fmt: skip
        field = FormField(id="f", label=label, required=True)
        assert confirmed_answer(field, person, PostingContext("Acme", "CA")) is None
    home = person.personal_info.location
    state = FormField(id="f", label="State/Province", required=True)
    assert home is not None and confirmed_answer(state, person, PostingContext("Acme", "CA")) == home.region


_PAIR = (("s", "Do you require sponsorship?"), ("w", "Are you legally authorized to work in the country of this role?"))
_ASKED = tuple(label for _, label in _PAIR)


@pytest.mark.parametrize(("country", "confirmed", "says", "values", "left"), [
    ("US", [("CA", True, False)], "Yes", {}, _ASKED),  # no confirmed entry for the country
    ("US", [], "Yes", {}, _ASKED),  # nothing confirmed at all
    ("CA", [("CA", True, False)], "Yes", {"w": "Yes"}, _ASKED[:1]),  # the model's untrue "Yes" is dropped
    ("CA", [("CA", True, False)], "No", {"s": "No"}, _ASKED[1:]),
    ("CA", [("CA", False, True)], "Yes", {"s": "Yes"}, _ASKED[1:]),
])  # fmt: skip
@_sync
async def test_a_page_of_legal_questions_takes_only_what_the_profile_bears_out(
    tmp_path: Path, country: str, confirmed: list[tuple[str, bool, bool]], says: str, values: dict[str, str],
    left: tuple[str, ...],
) -> None:
    rig = _Rig(tmp_path, answers={"s": says, "w": says})
    rig.posted_in(country)
    rig.confirm(*(_authorization(*entry) for entry in confirmed))
    page = HtmlPage([_form(*(_select(key, label, _YN, blank="") for key, label in _PAIR), final=True)])
    assert await rig.fill(page) == left
    assert {k: v for k, v in (await _values(page)).items() if v} == values
    assert bool(rig.writer.requests) is bool(values)


@pytest.mark.parametrize(("label", "free", "sponsored"), [
    ("Do you now, or will you in the future, require immigration sponsorship to work for Example Corp in Canada?",
     ["No"], ["Yes"]),
    ("Will you now or in the future require sponsorship to work at Example Corp Canada?", ["No"], ["Yes"]),
    ("Will you now or in the future require visa sponsorship for employment at Example Corp?", ["No"], ["Yes"]),
    ("Will you require Example Corp’s sponsorship to work in Canada?", ["No"], ["Yes"]),
    ("Are you authorized to work lawfully in Canada for Example Corp?", ["Yes"], ["Yes"]),
    ("Will you require sponsorship to work for Example Corp in the United Arab Emirates?", [], []),
    ("Will you require sponsorship to work for Example Corp in Canada or Germany?", [], []),
])  # fmt: skip
def test_a_question_that_names_the_employer_is_judged_like_any_other(
    label: str, free: list[str], sponsored: list[str]
) -> None:
    posting = PostingContext("Example Corp", "CA")
    assert _allowed(label, _candidate(False), posting) == free
    assert _allowed(label, _candidate(True), posting) == sponsored


def test_an_employer_named_after_a_country_does_not_change_the_country_asked_about() -> None:
    label = "Are you authorized to work for Example Germany?"
    assert _allowed(label, _candidate(False), PostingContext("Example Germany", "CA")) == ["Yes"]


@pytest.mark.parametrize("option", ["Yes, I hold a work permit", "Yes, as a citizen", "Yes, but only until June"])
def test_an_option_that_says_more_than_the_owner_did_is_never_picked(option: str) -> None:
    label = "Are you authorized to work in Canada?"
    assert _allowed(label, _candidate(False), PostingContext("X", "CA"), (option, "No")) == []


def test_an_option_that_promises_the_other_fact_needs_both_answers() -> None:
    label, options = "Are you authorized to work in Canada?", ("Yes, for any employer", "Yes, with sponsorship", "No")
    assert _allowed(label, _candidate(True), PostingContext("X", "CA"), options) == []
    assert _allowed(label, _candidate(False), PostingContext("X", "CA"), options) == [options[0]]


@pytest.mark.parametrize(("other", "expected"), [
    ("Are you legally authorized to work in the US?", []), ("Are you authorized to work in Canada?", ["No"]),
    ("Are you authorized to work for Example US?", ["No"]),
])  # fmt: skip
def test_a_form_that_asks_about_another_country_leaves_the_open_question(other: str, expected: list[str]) -> None:
    """Live: a Vancouver job used the form of its US jobs, so "No" from the Canadian answer could be false."""
    person, posting = _with(_authorization("CA", True, False)), PostingContext("Example US", "CA")
    label = "Will you now or in the future require sponsorship for work authorization?"
    assert _allowed(label, person, posting, _YN, other) == expected
    assert _allowed("Do you require sponsorship to work in Canada?", person, posting, _YN, other) == ["No"]


_AFFIRM_STYLE = ("He/him/his", "She/her/hers", "They/them/theirs", "My pronouns are not listed", "I prefer not to say",
                 "I prefer to self describe")  # fmt: skip


@pytest.mark.parametrize(("options", "expected"), [
    (_AFFIRM_STYLE, "I prefer not to say"), (("He / Him", "She / Her"), None), ((), None),
])  # fmt: skip
def test_pronouns_are_never_guessed(options: tuple[str, ...], expected: str | None) -> None:
    field = FormField(id="p", label="Pronouns\n", kind="select" if options else "text", options=options, required=True)
    candidate = build_candidate(sample_forms_candidate())
    assert confirmed_answer(field, candidate, PostingContext("X", "CA")) == expected


@pytest.mark.parametrize(("label", "options"), [
    ("Gender", ("Woman", "Man", "Decline to answer")),
    ("Which categories describe you?", ("Hispanic or Latino", "I prefer not to say")),
])  # fmt: skip
def test_eeo_is_declined_even_when_only_the_options_name_it(label: str, options: tuple[str, ...]) -> None:
    field = FormField(id="q", label=label, kind="select", options=options, required=True)
    assert is_eeo(field) and not may_ask(field)
    assert confirmed_answer(field, build_candidate(sample_forms_candidate()), PostingContext("X", "CA")) == options[-1]
