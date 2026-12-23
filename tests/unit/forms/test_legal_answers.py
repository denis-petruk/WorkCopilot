"""Legal and sensitive questions fail closed: code answers only a known question from a confirmed fact."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from job_automation.candidate.domain.models import ApplicationProfile, Candidate
from job_automation.forms.domain.fill import expected, is_sensitive, legal_question
from job_automation.forms.domain.page import FormField
from job_automation.forms.domain.profile_answers import PostingContext, classify_question, profile_facts, resolve_field
from job_automation.jobs.domain.models import JobLocation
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
    ("Are you legally authorized to work in the US for any employer?", OWNER),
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
        posting = PostingContext(employer="X", title="Dev", country="CA", source="Greenhouse", summary="")
        found = resolve_field(field, profile_facts(candidate), posting)
        given = expected(candidate, field) or (None if found is None else found.value)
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
    assert expected(_candidate(False), field) == "No" and expected(_candidate(True), field) is None


def _rig(tmp_path: Path, *entries: dict[str, Any]) -> _Rig:
    rig = _Rig(tmp_path)
    rig.confirm(*(_authorization(**e) for e in entries), notice_period_days=14)
    return rig


def _answer(rig: _Rig, label: str, options: tuple[str, ...] = _YN, country: str = "CA") -> str | None:
    """What Python puts in a field with this label: the confirmed value, else the resolver's, else nothing."""
    field = FormField(id="f", label=label, kind="select" if options else "text", options=options, required=True)
    value = expected(rig.candidate, field)
    if value is None:
        posting = PostingContext(employer="Acme", title="Engineer", country=country, source=None, summary="")
        found = resolve_field(field, profile_facts(rig.candidate), posting)
        value = found.value if found else None
    return value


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
        assert classify_question(label) is None and _answer(rig, label, ()) is None
    assert classify_question("Please state why you want to join") is None
    assert classify_question("Which state do you live in?") == "region"
    assert _answer(rig, "I have read the privacy notice", ()) is None
    assert _answer(rig, "Notice period (days)", ()) == "14"
    assert _answer(rig, "How much notice do you need to give?", ()) == "14"


def _missing(*labels: str) -> tuple[str, ...]:
    return tuple(f"MISSING:{label}" for label in labels)


_DESC = ("I will require sponsorship now or in the future", "I will not require sponsorship")
_US_QUESTIONS = (
    ("s1", "Will you require sponsorship to work in the US?", _YN),
    ("s2", "Sponsorship requirement for employment in the US", _DESC),
    ("w1", "Are you authorized to work in the US?", _YN),
)
_US_ASKED = _missing(
    _US_QUESTIONS[0][1], f"{_US_QUESTIONS[1][1]} — choose one: {' / '.join(_DESC)}", _US_QUESTIONS[2][1]
)
_REQUIRE = "Do you require sponsorship?"
_BARE = (("s1", _REQUIRE, _YN), ("w1", "Are you authorized to work in the US?", _YN))
_ROLE = (("w1", "Are you legally authorized to work in the country of this role?", _YN),)


@pytest.mark.parametrize(("country", "confirmed", "questions", "values", "reasons"), [
    ("US", None, _US_QUESTIONS, {}, _US_ASKED),  # no confirmed entry for the country
    ("US", [("US", False, True)], _US_QUESTIONS, {"s1": "Yes", "s2": _DESC[0], "w1": "No"}, ()),
    ("CA", None, (("s1", _REQUIRE, _YN), ("w1", "Are you legally authorized to work?", _YN)),
     {"s1": "No", "w1": "Yes"}, ()),
    ("US", [("US", True, False)], (("s1", _REQUIRE, ("Option A", "Option B")),), {},
     _missing(f"{_REQUIRE} — choose one: Option A / Option B")),
    ("US", [], _BARE, {}, _missing(*(label for _, label, _ in _BARE))),  # no application profile at all
    # a resume default answers nothing until the owner confirms it
    ("CA", [("CA", True, False, "resume_default")],
     (("s1", "Will you now or in the future require sponsorship?", _YN),
      ("w1", "Are you legally authorized to work in the country where this job is located?", _YN)), {},
     _missing("Will you now or in the future require sponsorship?",
              "Are you legally authorized to work in the country where this job is located?")),
    # a label naming no country reaches the posting-country resolver, which once answered "Yes" for any entry
    ("CA", [("CA", False, True)], _ROLE, {"w1": "No"}, ()),
])  # fmt: skip
@_sync
async def test_a_page_of_legal_questions_is_filled_from_confirmed_facts_only(
    tmp_path: Path, country: str, confirmed: list[tuple[Any, ...]] | None,
    questions: tuple[tuple[str, str, tuple[str, ...]], ...], values: dict[str, str], reasons: tuple[str, ...],
) -> None:
    rig = _Rig(tmp_path)
    facts = rig.job.posting.model_copy(update={"location": JobLocation(country_code=country)})
    rig.job = rig.job.model_copy(update={"posting": facts})
    if confirmed == []:
        rig.candidate = rig.candidate.model_copy(update={"application_profile": ApplicationProfile()})
    elif confirmed is not None:
        rig.confirm(*(
            _authorization(code, allowed, sponsor, **({"source": source[0]} if source else {}))
            for code, allowed, sponsor, *source in confirmed
        ))  # fmt: skip
    page = HtmlPage([_form(*(_select(*question) for question in questions), final=True)])
    step = await rig.fill(page)
    assert {k: v for k, v in (await _values(page)).items() if v} == values
    assert step.reasons == reasons and step.status == ("parked" if reasons else "review")
    assert rig.llm.dispatched_calls == 0
