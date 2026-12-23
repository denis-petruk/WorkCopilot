"""Legal and sensitive questions fail closed: code answers only a known question from a confirmed fact."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from job_automation.candidate.domain.models import ApplicationProfile, Candidate
from job_automation.forms.domain.fill import is_sensitive, legal_question
from job_automation.forms.domain.page import FormField
from job_automation.forms.domain.profile_answers import PostingContext, confirmed_answer, page_answers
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
     SPONSOR),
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
    ("Are you authorized to work in the country where this role is located without restriction?", OWNER),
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
    ("Are you legally authorized to work in the country where you are applying (Canada or US)?", OWNER),
    ("If you are not authorized to work in this location, what sponsorship would you require?", OWNER),
    ("Will you require sponsorship for a visa to remain in your current location?", SPONSOR),
    ("We cannot sponsor anyone. Will you require sponsorship to work in Canada?", OWNER),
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
    ("Can you work in Canada without restriction?", OWNER),
    ("Are you legally able to drive in Canada?", OWNER),
    ("Is your right to work subject to any conditions?", OWNER),
    ("Does your work permit expire within 12 months?", OWNER),
    ("Work permit expiry date", OWNER),
    ("Work authorization", OWNER),
    ("What is your work authorization status in Canada?", OWNER),
    ("Have you previously been sponsored for a visa?", OWNER),
    ("Do you have unrestricted right to work in Canada, or do you need sponsorship?", OWNER),
    ("Are you legally authorized to work in Canada and will you require sponsorship?", OWNER),
    ("Are you a permanent resident or otherwise legally entitled to work?", OWNER),
    ("Are you legally authorized to work in the US for any employer?", WITHOUT),
    ("Are you authorized to work in Canada or the United States?", OWNER),
    ("Are you currently employed by a visa sponsor?", OWNER),
    ("Have you ever been refused a visa?", OWNER),
    ("Please list your visa type", OWNER),
    ("Are you related to a sponsor of the company?", OWNER),
    ("Do you have legally binding obligations to your current employer?", OWNER),
    ("Have you led executive sponsor relationships?", OWNER),
    ("Do you have experience with authorized vendors?", OWNER),
    ("Does your current employer sponsor your visa?", OWNER),
    ("Will you not require sponsorship?", OWNER),
    ("I am legally authorized to work in Canada.", OWNER),
]


def _candidate(requires_sponsorship: bool) -> Candidate:
    candidate = build_candidate(sample_forms_candidate())
    entries = [_authorization(code, True, requires_sponsorship) for code in ("CA", "US", "GB")]
    profile = candidate.application_profile.model_copy(update={"work_authorizations": entries})
    return candidate.model_copy(update={"application_profile": profile})


@pytest.mark.parametrize(("label", "kind"), _CASES)
def test_only_known_question_forms_are_answered_by_code(label: str, kind: str | None) -> None:
    assert legal_question(label) == kind
    for sponsorship in (False, True):
        candidate = _candidate(sponsorship)
        field = FormField(id="f", label=label, kind="select", options=("Yes", "No"), required=True)
        given = confirmed_answer(field, candidate, PostingContext("X", "CA", "Greenhouse"))
        yes = {AUTH: True, SPONSOR: sponsorship, WITHOUT: not sponsorship}.get(kind or "")
        if kind is OWNER:
            assert given is None
        elif given is not None:  # a question naming no country is answered for the posting's country
            assert given == ("Yes" if yes else "No")
        else:
            pytest.fail(f"no answer for a known form: {label}")


def test_a_current_only_sponsorship_question_is_the_owners_when_sponsorship_is_needed_later() -> None:
    field = FormField(id="f", label="Do you currently require sponsorship to work in Canada?", kind="select",
                      options=_YN, required=True)  # fmt: skip
    posting = PostingContext("X", None, "Greenhouse")
    assert confirmed_answer(field, _candidate(False), posting) == "No"
    assert confirmed_answer(field, _candidate(True), posting) is None


def _rig(tmp_path: Path, *entries: dict[str, Any]) -> _Rig:
    rig = _Rig(tmp_path)
    rig.confirm(*(_authorization(**e) for e in entries), notice_period_days=14)
    return rig


def _answer(rig: _Rig, label: str, options: tuple[str, ...] = _YN, country: str = "CA") -> str | None:
    field = FormField(id="f", label=label, kind="select" if options else "text", options=options, required=True)
    return confirmed_answer(field, rig.candidate, PostingContext("Acme", country, "Greenhouse"))


_CA = {"code": "CA", "authorized": True, "sponsorship": False}


@pytest.mark.parametrize(
    "label",
    [
        "Are you authorized to work in the US?",
        "Will you require sponsorship to work in the US?",
        "Do you require sponsorship?",
        "Are you legally authorized to work in this country?",
    ],
)
def test_country_without_a_confirmed_entry_is_left_to_the_user(tmp_path: Path, label: str) -> None:
    assert _answer(_rig(tmp_path, _CA), label, country="US") is None


def test_unset_sponsorship_is_never_answered_no(tmp_path: Path) -> None:
    rig = _rig(tmp_path, {"code": "CA", "authorized": False})
    assert _answer(rig, "Will you require sponsorship to work in Canada?") is None
    assert _answer(rig, "Will you require sponsorship?") is None


@pytest.mark.parametrize(
    ("authorized", "sponsorship", "answer"),
    [(True, False, "Yes"), (True, True, "No"), (False, False, "No"), (False, None, "No"), (True, None, None)],
)
def test_authorized_without_sponsorship_combines_both_facts(
    tmp_path: Path, authorized: bool, sponsorship: bool | None, answer: str | None
) -> None:
    rig = _rig(tmp_path, {"code": "CA", "authorized": authorized, "sponsorship": sponsorship})
    for label in (
        "Are you legally authorized to work in Canada without sponsorship?",
        "Are you legally authorized to work without requiring sponsorship?",
        "Do you have the unrestricted right to work in the country where this role is located?",
    ):
        assert _answer(rig, label) == answer


@pytest.mark.parametrize(("label", "given"), [
    ("Are you authorized to work in Canada and will you require sponsorship?", None),
    ("Are you authorized to work in Canada, or do you need visa sponsorship?", None),
    ("Work authorization status in Canada", None),
    ("Will you require visa sponsorship to maintain work authorization in Canada?", "No"),
])  # fmt: skip
def test_two_questions_or_a_status_question_are_left_to_the_user(tmp_path: Path, label: str, given: str | None) -> None:
    assert _answer(_rig(tmp_path, _CA), label) == given


@pytest.mark.parametrize(
    "label",
    [
        "Are you a US citizen?", "Citizenship status", "Do you identify as transgender?", "What is your age group?",
        "What is your age?", "Religion", "Religious affiliation", "Marital status", "Arbitration agreement",
        "Background check authorization", "National Insurance number", "Tax identification number", "Tax ID",
        "Work authorization status", "Do you have work authorization in the US?", "Immigration status",
        "Please state your salary expectations", "Desired compensation", "Expected pay rate", "Compensation",
        "I have read the privacy notice", "I certify the information is true",
        "I certify that the information provided is true and complete", "I authorise a background check",
        "I authorize Example Corp to run a background check",
    ],
)  # fmt: skip
def test_sensitive_labels(label: str) -> None:
    assert is_sensitive(label)


@pytest.mark.parametrize(
    "label",
    [
        "Why us?", "Programming languages", "How did you hear about us?", "Message to the hiring team",
        "Describe your experience with data management", "Please state why you want to join", "State/Province",
        "Which state do you live in?", "Do you have any certifications?", "Are you willing to relocate?",
        "Describe a project you built", "Tell us about your background", "Notice period (days)", "Website",
        "Describe your experience as a citizen developer", "What page did you see this on?",
    ],
)  # fmt: skip
def test_ordinary_labels_stay_non_sensitive(label: str) -> None:
    assert not is_sensitive(label)


def test_salary_is_not_the_province_and_privacy_notice_is_not_the_notice_period(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    for label in ("Please state your salary expectations", "Desired salary in this region",
                  "What are your salary expectations for this location?"):  # fmt: skip
        assert _answer(rig, label, ()) is None
    assert _answer(rig, "Please state why you want to join", ()) is None
    home = rig.candidate.personal_info.location
    assert home is not None and _answer(rig, "Which state do you live in?", ()) == home.region
    assert _answer(rig, "I have read the privacy notice", ()) is None
    assert _answer(rig, "Notice period (days)", ()) == "14"
    assert _answer(rig, "How much notice do you need to give?", ()) == "14"


_DESC = ("I will require sponsorship now or in the future", "I will not require sponsorship")
_US_QUESTIONS = (
    ("s1", "Will you require sponsorship to work in the US?", _YN),
    ("s2", "Sponsorship requirement for employment in the US", _DESC),
    ("w1", "Are you authorized to work in the US?", _YN),
)
_US_ASKED = tuple(label for _, label, _ in _US_QUESTIONS)
_REQUIRE = "Do you require sponsorship?"
_BARE = (("s1", _REQUIRE, _YN), ("w1", "Are you authorized to work in the US?", _YN))
_ROLE = (("w1", "Are you legally authorized to work in the country of this role?", _YN),)


@pytest.mark.parametrize(("country", "confirmed", "questions", "values", "left"), [
    ("US", None, _US_QUESTIONS, {}, _US_ASKED),  # no confirmed entry for the country
    ("US", [("US", False, True)], _US_QUESTIONS, {"s1": "Yes", "s2": _DESC[0], "w1": "No"}, ()),
    ("CA", None, (("s1", _REQUIRE, _YN), ("w1", "Are you legally authorized to work?", _YN)),
     {"s1": "No", "w1": "Yes"}, ()),
    ("US", [("US", True, False)], (("s1", _REQUIRE, ("Option A", "Option B")),), {},
     (_REQUIRE,)),
    ("US", [], _BARE, {}, tuple(label for _, label, _ in _BARE)),  # no application profile at all
    # a resume default answers nothing until the owner confirms it
    ("CA", [("CA", True, False, "resume_default")],
     (("s1", "Will you now or in the future require sponsorship?", _YN),
      ("w1", "Are you legally authorized to work in the country where this job is located?", _YN)), {},
     ("Will you now or in the future require sponsorship?",
              "Are you legally authorized to work in the country where this job is located?")),
    # a label naming no country reaches the posting-country resolver, which once answered "Yes" for any entry
    ("CA", [("CA", False, True)], _ROLE, {"w1": "No"}, ()),
])  # fmt: skip
@_sync
async def test_a_page_of_legal_questions_is_filled_from_confirmed_facts_only(
    tmp_path: Path, country: str, confirmed: list[tuple[Any, ...]] | None,
    questions: tuple[tuple[str, str, tuple[str, ...]], ...], values: dict[str, str], left: tuple[str, ...],
) -> None:
    rig = _Rig(tmp_path)
    rig.posted_in(country)
    if confirmed == []:
        rig.candidate = rig.candidate.model_copy(update={"application_profile": ApplicationProfile()})
    elif confirmed is not None:
        rig.confirm(*(
            _authorization(code, allowed, sponsor, **({"source": source[0]} if source else {}))
            for code, allowed, sponsor, *source in confirmed
        ))  # fmt: skip
    page = HtmlPage([_form(*(_select(*question) for question in questions), final=True)])
    assert await rig.fill(page) == left
    assert {k: v for k, v in (await _values(page)).items() if v} == values
    assert rig.writer.requests == []


@pytest.mark.parametrize(
    ("label", "free", "sponsored"),
    [
        ("Do you now, or will you in the future, require immigration sponsorship to work for Example Corp in Canada?",
         "No", "Yes"),
        ("Will you now or in the future require sponsorship to work at Example Corp Canada?", "No", "Yes"),
        ("Will you now or in the future require visa sponsorship for employment at Example Corp?", "No", "Yes"),
        ("Will you require Example Corp's sponsorship to continue or extend your work authorization status?",
         "No", "Yes"),
        ("Will you require Example Corp’s sponsorship to work in Canada?", "No", "Yes"),
        # With a sponsor the answer depends on which employer it is, so it is left to the owner.
        ("Are you authorized to work lawfully in Canada for Example Corp?", "Yes", None),
        ("Do you have a legal right to work in Canada if hired by Example Corp?", "Yes", None),
        ("Will you require sponsorship to work for Another Company in Canada?", None, None),
        ("Will you require sponsorship to work for Example Corp in the United Arab Emirates?", None, None),
        ("Will you require sponsorship to work for Example Corp in Canada or the United States?", None, None),
        ("If hired, would Example Corp have to sponsor you in Canada?", None, None),
    ],
)
def test_a_question_that_names_the_employer_is_answered_for_that_employer_only(
    label: str, free: str | None, sponsored: str | None
) -> None:
    field = FormField(id="f", label=label, kind="select", options=_YN, required=True)
    posting = PostingContext("Example Corp", "CA", "Greenhouse")
    assert confirmed_answer(field, _candidate(False), posting) == free
    assert confirmed_answer(field, _candidate(True), posting) == sponsored


def test_an_employer_named_after_a_country_does_not_change_the_country_asked_about() -> None:
    field = FormField(id="f", label="Are you authorized to work for Example Germany?", kind="select", options=_YN)
    assert confirmed_answer(field, _candidate(False), PostingContext("Example Germany", "CA", "Greenhouse")) == "Yes"


def test_the_country_of_residence_is_the_one_in_the_profile() -> None:
    field = FormField(id="f", label="Do you require visa sponsorship to work in your country of residence?",
                      kind="select", options=_YN)  # fmt: skip
    needs = _candidate(True)
    assert needs.personal_info.location and needs.personal_info.location.country
    assert confirmed_answer(field, needs, PostingContext("X", "DE", "Greenhouse")) == "Yes"
    nowhere = needs.model_copy(update={"personal_info": needs.personal_info.model_copy(update={"location": None})})
    assert confirmed_answer(field, nowhere, PostingContext("X", "CA", "Greenhouse")) is None


@pytest.mark.parametrize("option", ["Yes, I hold a work permit", "Yes, as a citizen", "Yes, but only until June"])
def test_an_option_that_says_more_than_the_owner_did_is_left_empty(option: str) -> None:
    field = FormField(id="f", label="Are you authorized to work in Canada?", kind="select", options=(option, "No"))
    assert confirmed_answer(field, _candidate(False), PostingContext("X", "CA", "Greenhouse")) is None


def test_an_option_that_promises_the_other_fact_needs_both_answers() -> None:
    options = ("Yes, I need sponsorship", "No, I am authorized to work for any employer")
    field = FormField(id="f", label="Will you require sponsorship?", kind="select", options=options)
    posting = PostingContext("X", "CA", "Greenhouse")
    assert confirmed_answer(field, _candidate(False), posting) == options[1]
    needs = field.model_copy(update={"options": ("Yes, I require sponsorship for work authorization", options[1])})
    assert confirmed_answer(needs, _candidate(True), posting) == needs.options[0]
    unauthorized = _candidate(False)
    entries = [_authorization("CA", False, False)]
    profile = unauthorized.application_profile.model_copy(update={"work_authorizations": entries})
    unauthorized = unauthorized.model_copy(update={"application_profile": profile})
    assert confirmed_answer(field, unauthorized, posting) is None


@pytest.mark.parametrize(
    ("other", "expected"),
    [("Are you legally authorized to work in the US?", None), ("Are you authorized to work in Canada?", "No"),
     ("Are you authorized to work for Example US?", "No")],
)
def test_a_form_that_asks_about_another_country_leaves_the_open_question(other: str, expected: str | None) -> None:
    """Live: a Vancouver job used the form of its US jobs, so "No" from the Canadian answer could be false."""
    facts = ApplicationProfile(work_authorizations=[_authorization("CA", True, False)])
    candidate = build_candidate(sample_forms_candidate()).model_copy(update={"application_profile": facts})
    labels = {
        "open": "Will you now or in the future require sponsorship for work authorization?",
        "named": "Do you require sponsorship to work in Canada?", "other": other,
    }
    fields = [FormField(id=key, kind="select", label=label, options=_YN) for key, label in labels.items()]
    answers = page_answers(fields, candidate, PostingContext("Example US", "CA", "Greenhouse"))
    assert answers["open"] == expected and answers["named"] == "No"


def test_a_job_found_on_a_job_board_is_never_said_to_come_from_the_company_website() -> None:
    field = FormField(id="heard", kind="select", label="How did you hear about this job?")
    candidate, posting = build_candidate(sample_forms_candidate()), PostingContext("Acme", "CA", "Greenhouse")
    cases = {("Company website", "Job board", "A friend"): "Job board", ("Our website", "LinkedIn", "Other"): "Other",
             ("Our website", "A friend"): None}
    for options, expected in cases.items():
        assert confirmed_answer(field.model_copy(update={"options": options}), candidate, posting) == expected


_AFFIRM_STYLE = ("He/him/his", "She/her/hers", "They/them/theirs", "My pronouns are not listed", "I prefer not to say",
                 "I prefer to self describe")  # fmt: skip


@pytest.mark.parametrize(("said", "options", "expected"), [
    ("he/him", _AFFIRM_STYLE, "He/him/his"), ("she/her", _AFFIRM_STYLE, "She/her/hers"),
    ("they/them", _AFFIRM_STYLE, "They/them/theirs"), ("decline", _AFFIRM_STYLE, "I prefer not to say"),
    ("xe/xem", _AFFIRM_STYLE, None), (None, _AFFIRM_STYLE, "I prefer not to say"),
    ("he/him", ("He / Him", "She / Her"), "He / Him"), ("xe/xem", (), "xe/xem"), ("decline", (), None),
])  # fmt: skip
def test_pronouns_are_the_owners_words_or_left_empty(
    said: str | None, options: tuple[str, ...], expected: str | None
) -> None:
    candidate = build_candidate(sample_forms_candidate())
    profile = candidate.application_profile.model_copy(update={"pronouns": said})
    field = FormField(id="p", label="Pronouns\n", kind="select" if options else "text", options=options, required=True)
    given = confirmed_answer(
        field, candidate.model_copy(update={"application_profile": profile}), PostingContext("X", "CA", "Greenhouse")
    )
    assert given == expected
