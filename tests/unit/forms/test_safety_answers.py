"""Fail-closed legal, sensitive and choice-control answers (synthetic pages only)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from job_automation.candidate.domain.models import ApplicationProfile, WorkAuthorization
from job_automation.forms.application.toolbox import FormToolbox
from job_automation.forms.domain.fill import expected, is_sensitive, route_page
from job_automation.forms.domain.page import FormField, PageSnapshot
from job_automation.forms.domain.profile_answers import PostingContext, classify_question, profile_facts, resolve_field
from tests.support.forms_rig import _form, _Rig, _sync
from tests.support.html_page import HtmlPage

_YN = ("Yes", "No")


def _rig(tmp_path: Path, *entries: dict[str, object]) -> _Rig:
    rig = _Rig(tmp_path)
    auths = [
        WorkAuthorization.model_validate({"confirmed_at": datetime(2026, 12, 18, tzinfo=UTC), **e}) for e in entries
    ]
    rig.candidate = rig.candidate.model_copy(
        update={"application_profile": ApplicationProfile(work_authorizations=auths, notice_period_days=14)}
    )
    return rig


def _answer(rig: _Rig, label: str, options: tuple[str, ...] = _YN, country: str = "CA") -> str | None:
    """What Python puts in a select with this label: the confirmed value, else the resolver's, else nothing."""
    field = FormField(id="f", label=label, kind="select" if options else "text", options=options, required=True)
    value = expected(rig.candidate, field)
    if value is None:
        posting = PostingContext(employer="Acme", title="Engineer", country=country, source=None, summary="")
        found = resolve_field(field, profile_facts(rig.candidate), posting)
        value = found.value if found else None
    return value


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
    rig = _rig(tmp_path, {"country_code": "CA", "authorized": True, "requires_sponsorship": False})
    assert _answer(rig, label, country="US") is None


def test_unset_sponsorship_is_never_answered_no(tmp_path: Path) -> None:
    rig = _rig(tmp_path, {"country_code": "CA", "authorized": False})
    assert _answer(rig, "Will you require sponsorship to work in Canada?") is None
    assert _answer(rig, "Will you require sponsorship?") is None


@pytest.mark.parametrize(
    ("authorized", "sponsorship", "answer"),
    [(True, False, "Yes"), (True, True, "No"), (False, False, "No"), (False, None, "No"), (True, None, None)],
)
def test_authorized_without_sponsorship_combines_both_facts(
    tmp_path: Path, authorized: bool, sponsorship: bool | None, answer: str | None
) -> None:
    rig = _rig(tmp_path, {"country_code": "CA", "authorized": authorized, "requires_sponsorship": sponsorship})
    for label in (
        "Are you legally authorized to work in Canada without sponsorship?",
        "Are you legally authorized to work without requiring sponsorship?",
    ):
        assert _answer(rig, label) == answer


@pytest.mark.parametrize(
    "label",
    [
        "Are you authorized to work in Canada and will you require sponsorship?",
        "Are you authorized to work in Canada, or do you need visa sponsorship?",
        "Work authorization status in Canada",
    ],
)
def test_two_questions_or_a_status_question_are_left_to_the_user(tmp_path: Path, label: str) -> None:
    rig = _rig(tmp_path, {"country_code": "CA", "authorized": True, "requires_sponsorship": False})
    assert _answer(rig, label) is None


def test_plain_sponsorship_to_keep_authorization_is_still_answered(tmp_path: Path) -> None:
    rig = _rig(tmp_path, {"country_code": "CA", "authorized": True, "requires_sponsorship": False})
    assert _answer(rig, "Will you require visa sponsorship to maintain work authorization in Canada?") == "No"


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


@_sync
async def test_the_model_cannot_set_a_checkbox_or_radio(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    page = HtmlPage([_form(
        '<label for="c">Subscribe to updates</label><input id="c" type="checkbox" required>',
        '<label for="r">Morning</label><input id="r" type="radio" value="1" required>',
    )])  # fmt: skip
    toolbox = FormToolbox(site="s", page=page, candidate=rig.candidate)
    result = await toolbox.fill_form_fields({"c": "true", "r": "1"})
    assert page.filled == [] and result["refused"] == {"c": "protected_field", "r": "protected_field"}
    seen = await toolbox.inspect_page()
    assert [f["editable"] for f in seen["fields"]] == [False, False]  # type: ignore[attr-defined]


def test_radio_group_member_is_never_answered_by_code_and_one_choice_answers_the_group(tmp_path: Path) -> None:
    rig = _rig(tmp_path, {"country_code": "CA", "authorized": True, "requires_sponsorship": False})
    yes, no = (
        FormField(id=i, label=f"Are you authorized to work in Canada? — {o}", kind="checkbox", required=True,
                  value=v, group="q")
        for i, o, v in (("a", "Yes", "false"), ("b", "No", "false"))
    )  # fmt: skip
    assert expected(rig.candidate, yes) is None and expected(rig.candidate, no) is None
    assert route_page(PageSnapshot(fields=(yes, no)), {}, {}).route == "park"
    picked = no.model_copy(update={"value": "true"})
    assert route_page(PageSnapshot(fields=(yes, picked)), {}, {}).route == "continue"


@_sync
async def test_a_placeholder_written_by_a_model_never_reaches_the_form(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    page = HtmlPage([_form('<label for="why">Why us?</label><textarea id="why" required></textarea>')])
    toolbox = FormToolbox(site="s", page=page, candidate=rig.candidate)
    result = await toolbox.fill_form_fields({"why": "I am [NAME] and I like it."})
    assert page.filled == [] and result["filled"] == []
