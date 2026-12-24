"""What code answers when nobody confirmed it: one rule each, and the same rules for five different people."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from job_automation.candidate.domain.facts import stated_origin, stated_terms
from job_automation.candidate.domain.models import ApplicationProfile, Candidate, PersonalInfo
from job_automation.forms.application.service import ASSUMED
from job_automation.forms.domain.fill import may_ask
from job_automation.forms.domain.page import FormField
from job_automation.forms.domain.profile_answers import code_answer
from job_automation.forms.domain.rules import Answer, PostingContext
from tests.support.forms_rig import _authorization, _field, _form, _Rig, _select, _sync
from tests.support.html_page import HtmlPage
from tests.support.people import AMERICAN, BOUND, CANADIAN, PEOPLE, SILENT, SPONSORED
from tests.support.sample_data import make_pair

_YN = ("Yes", "No")
_YND = ("Yes", "No", "I prefer not to say")
_POSTING = PostingContext("Acme", "CA", date(2026, 12, 23))
YES, NO, YES_ASSUMED, NO_ASSUMED = Answer("Yes"), Answer("No"), Answer("Yes", True), Answer("No", True)


def _ask(
    person: Candidate, label: str, options: tuple[str, ...] = _YN, posting: PostingContext = _POSTING
) -> Answer | None:
    field = FormField(id="q", label=label, kind="select" if options else "text", options=options, required=True)
    assert not may_ask(field) or not options  # a model is never asked
    return code_answer(field, (), person, posting)


# --- the right to work follows from where they live, their citizenship, and first of all what they confirmed ------

@pytest.mark.parametrize(("person", "canada", "states"), [
    (CANADIAN, (YES_ASSUMED, NO_ASSUMED), (NO_ASSUMED, YES_ASSUMED)),
    (AMERICAN, (NO_ASSUMED, YES_ASSUMED), (YES_ASSUMED, NO_ASSUMED)),
    (SPONSORED, (YES_ASSUMED, YES_ASSUMED), (NO_ASSUMED, YES_ASSUMED)),  # the résumé says so
    (SILENT, (YES_ASSUMED, NO_ASSUMED), (NO_ASSUMED, YES_ASSUMED)),  # wrong, and known: nothing says so
    (BOUND, (YES_ASSUMED, NO_ASSUMED), (NO_ASSUMED, YES_ASSUMED)),
])  # fmt: skip
def test_the_right_to_work_and_sponsorship_never_contradict(
    person: Candidate, canada: tuple[Answer, Answer], states: tuple[Answer, Answer]
) -> None:
    for country, (right, sponsor) in (("Canada", canada), ("the United States", states)):
        assert _ask(person, f"Are you legally authorized to work in {country}?") == right
        assert _ask(person, f"Will you now or in the future require sponsorship to work in {country}?") == sponsor


def test_a_citizen_may_work_there_without_living_there() -> None:
    assert _ask(SPONSORED, "Are you authorized to work in India?") == YES_ASSUMED


@pytest.mark.parametrize(("line", "countries"), [
    ("Requires sponsorship to work in Canada", ["CA"]), ("Will need visa sponsorship", []),
    ("Work authorization: sponsorship required", []), ("Will require H-1B sponsorship in the US", ["US"]),
    ("No sponsorship required", None), ("I do not need sponsorship", None), ("Can work without sponsorship", None),
    ("Raised $20,000 in event sponsorship", None), ("Python, Go", None),
])  # fmt: skip
def test_the_need_for_a_sponsor_is_read_from_the_resume(line: str, countries: list[str] | None) -> None:
    assert stated_terms("Pat Doe\n" + line + "\nBuilt a tool")["sponsor_in"] == countries


def test_a_stated_need_holds_at_home_or_in_the_country_it_names_and_not_for_a_citizen() -> None:
    def needs(person: Candidate, line: str) -> Answer | None:
        profile = ApplicationProfile().model_copy(update=stated_terms(line))
        asked = person.model_copy(update={"application_profile": profile})
        return _ask(asked, "Do you need sponsorship to work in Canada?")

    assert needs(SILENT, "Requires sponsorship") == YES_ASSUMED
    assert needs(SILENT, "Requires sponsorship to work in the US") == NO_ASSUMED
    assert needs(CANADIAN, "Requires sponsorship") == NO_ASSUMED


def test_being_able_to_work_weekends_is_not_a_right() -> None:
    field = FormField(id="q", label="Are you able to work two weekends a month?", kind="select", options=_YN,
                      required=True)  # fmt: skip
    assert may_ask(field) and code_answer(field, (), CANADIAN, _POSTING) is None
    assert _ask(CANADIAN, "Are you able to work in the US?") == NO_ASSUMED


def test_a_state_with_the_name_of_a_country_is_not_that_country() -> None:
    label, posting = "Are you authorized to work in Georgia?", PostingContext("Acme", "US", date(2026, 12, 23))
    assert _ask(AMERICAN, label, _YN, posting) == YES_ASSUMED and _ask(CANADIAN, label, _YN, posting) == NO_ASSUMED


def test_a_confirmed_answer_wins_over_every_rule() -> None:
    profile = ApplicationProfile(work_authorizations=[_authorization("CA", False, True)])
    person = CANADIAN.model_copy(update={"application_profile": profile})
    assert _ask(person, "Are you authorized to work in Canada?") == NO
    assert _ask(person, "Do you need sponsorship to work in Canada?") == YES


@pytest.mark.parametrize(("person", "answer"), [
    (CANADIAN, "I may work for any employer there."), (AMERICAN, "I will require sponsorship"),
    (SPONSORED, "I will require sponsorship"),
])  # fmt: skip
def test_a_list_of_statements_gets_the_true_one(person: Candidate, answer: str) -> None:
    options = ("I may work for any employer there.", "I will require sponsorship", "My status is unknown.")
    found = _ask(person, "Work Authorization", options)
    assert found is not None and found.value == answer


def test_the_countries_with_a_free_right_are_named() -> None:
    label = "In what countries do you have the unrestricted right to work?"
    assert [found.value for p in PEOPLE.values() if (found := _ask(p, label, ()))] == [
        "Canada", "United States", "India", "Canada", "Canada, India"]


# --- citizenship -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("label", "answers"), [
    ("Are you a US citizen?", (NO, YES, NO, NO_ASSUMED, NO)),
    ("Are you a citizen of Canada?", (YES, NO, NO, None, NO)),  # one lives there and says nothing
    ("Are you a citizen or permanent resident of Canada?", (YES, NO, None, None, None)),
    ("Are you a U.S. person as defined by ITAR?", (NO, YES, NO, NO_ASSUMED, NO)),
    ("Is your country of citizenship one of the following: Cuba, Iran or North Korea?", (NO, NO, NO, NO_ASSUMED, NO)),
    ("Is your country of citizenship one of the following: Cuba, India or Syria?", (NO, NO, YES, NO_ASSUMED, YES)),
    ("Does your passport open a TN visa, for citizens of Canada and Mexico?", (None, None, None, None, None)),
])  # fmt: skip
def test_citizenship_is_answered_for_the_country_asked_about(label: str, answers: tuple[Answer | None, ...]) -> None:
    assert tuple(_ask(person, label) for person in PEOPLE.values()) == answers


def test_an_open_question_about_citizenship_takes_the_field_or_the_decline_option() -> None:
    label, options = "What is your citizenship?", ("Canada", "India", "United States of America", "Prefer not to say")
    assert _ask(CANADIAN, label, options) == Answer("Canada") and _ask(CANADIAN, label, ()) == Answer("Canada")
    assert _ask(AMERICAN, label, options) == Answer("United States of America")
    assert _ask(BOUND, label, options) == Answer("Prefer not to say", True)
    assert _ask(BOUND, label, options[:-1]) is None and _ask(BOUND, label, ()) is None  # no country is guessed


def test_a_list_of_protected_statuses() -> None:
    options = ("A United States citizen or national", "A lawful permanent resident", "A refugee", "None of the above")
    label = "This role is subject to U.S. export controls. Which are you?"
    assert _ask(AMERICAN, label, options) == Answer(options[0]) and _ask(CANADIAN, label, options) == Answer(options[3])


# --- agreements, the employer, the start, marks and the I-9 -------------------------------------------------------

@pytest.mark.parametrize(("label", "silent", "stated"), [
    ("Are you subject to a non-compete agreement?", NO_ASSUMED, YES),
    ("Are you subject to any employment agreements and/or post-employment restrictions?", NO_ASSUMED, YES),
    ("May we contact your current employer?", YES_ASSUMED, NO),
])  # fmt: skip
def test_what_the_resume_states_wins_over_the_rule(label: str, silent: Answer, stated: Answer) -> None:
    assert _ask(CANADIAN, label) == silent and _ask(BOUND, label) == stated


@pytest.mark.parametrize(("label", "silent", "stated"), [
    ("Earliest start date", "2026-12-23", "2027-01-20"), ("When can you start?", "Immediately", "In 28 days"),
    ("Notice period (days)", "0 days", "28 days"), ("In which month could you start?", "December 2026", "January 2027"),
])  # fmt: skip
def test_the_start_is_at_once_unless_the_resume_names_a_notice_period(label: str, silent: str, stated: str) -> None:
    assert _ask(CANADIAN, label, ()) == Answer(silent, True) and _ask(BOUND, label, ()) == Answer(stated)


def test_marks_are_not_available_and_never_a_number() -> None:
    label = "What was your GPA?"
    assert _ask(CANADIAN, label, ()) == Answer("N/A", True)
    assert _ask(CANADIAN, label, ("3.5 - 4", "Not applicable")) == Answer("Not applicable", True)
    assert _ask(CANADIAN, label, ("3.5 - 4", "Prefer not to say")) == Answer("Prefer not to say", True)
    assert _ask(CANADIAN, label, ("3.5 - 4", "Below 3.5")) is None


def test_the_i9_follows_the_right_to_work_in_the_us() -> None:
    label = "We require an I-9 employment verification. Will you be able to complete it?"
    for name, person in PEOPLE.items():
        assert _ask(person, label) == (YES_ASSUMED if name == "american" else NO_ASSUMED)


def test_an_option_that_does_not_say_it_for_certain_leaves_the_field_empty() -> None:
    for label in ("Are you subject to a non-compete agreement?", "May we contact your current employer?"):
        assert _ask(CANADIAN, label, ("Maybe", "Let us talk")) is None
    assert _ask(CANADIAN, "May we contact your current employer?", ("Yes, now", "Yes, after an offer", "No")) is None


# --- the list before Submit --------------------------------------------------------------------------------------

@_sync
async def test_assumed_answers_are_typed_without_a_model_and_marked_in_the_list(tmp_path: Path) -> None:
    rig, told = _Rig(tmp_path), list[tuple[str, str]]()
    rig.candidate = CANADIAN
    page = HtmlPage([_form(
        _select("n", "Are you subject to a non-compete agreement?", _YN, blank=""), _field("s", "Earliest start date"),
        _select("c", "Are you a citizen of Canada?", _YND, blank=""),
        _select("w", "Are you legally authorized to work in the United States?", _YN, blank=""), final=True,
    )])  # fmt: skip
    left = await rig.service.fill(page, rig.job, make_pair(), rig.candidate, resume="r.pdf", letter="l.pdf",
                                  tell=lambda asked, given: told.append((asked, given)))  # fmt: skip
    assert left == () and rig.writer.requests == []
    assert (page.values["n"], page.values["c"], page.values["w"]) == ("No", "Yes", "No")
    said = dict(told)
    assert said["Are you subject to a non-compete agreement?"] == "No" + ASSUMED
    assert said["Are you legally authorized to work in the United States?"] == "No" + ASSUMED
    assert said["Earliest start date"].endswith(ASSUMED) and said["Are you a citizen of Canada?"] == "Yes"
    assert told[-1][0] == "Earliest start date"  # what binds the owner comes first


# --- what code reads in a résumé -----------------------------------------------------------------------------------

@pytest.mark.parametrize(("text", "found"), [
    ("Notice period: 4 weeks", {"notice_days": 28}), ("Notice: two weeks", {"notice_days": 14}),
    ("I have a 1 month notice", {"notice_days": 30}),
    ("Bound by a non-compete until June", {"bound_by_agreement": True}),
    ("Non-compete: until June 2027", {"bound_by_agreement": True}),
    ("Please do not contact my current employer", {"contact_employer": False}),
    ("Built a parser for non-compete clauses. Gave customers notice of 3 outages.", {}),
])  # fmt: skip
def test_terms_are_read_only_when_the_resume_states_them(text: str, found: dict[str, object]) -> None:
    assert {key: value for key, value in stated_terms(text).items() if value is not None} == found


@pytest.mark.parametrize(("line", "citizenship"), [
    ("Citizenship: Canada", "Canada"), ("Nationality: Brazilian", "Brazil"), ("Canadian citizen", "Canada"),
    ("US citizen", "United States"), ("Citizen of India", "India"), ("Dominican citizen", None),
    ("American citizen", None), ("Austrian citizen", None), ("Toronto, ON", None),
])  # fmt: skip
def test_citizenship_is_read_only_when_one_country_is_meant(line: str, citizenship: str | None) -> None:
    assert stated_origin([line], PersonalInfo()).get("citizenship") == citizenship


def test_the_country_is_read_from_the_address_and_not_from_the_citizenship() -> None:
    found = stated_origin(["Berlin, Germany · +49 30 1234567", "Citizen of India"], PersonalInfo())
    assert getattr(found["location"], "country", None) == "Germany" and found["citizenship"] == "India"
