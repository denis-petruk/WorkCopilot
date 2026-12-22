"""A required radio group or checkbox is one question with its choices, and the owner's answer reaches the form."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import pytest

from job_automation.forms.domain.fill import choices_of, expected, route_page
from job_automation.forms.domain.page import FormField, PageSnapshot
from tests.support.forms_rig import _form, _Rig, _sync
from tests.support.html_page import HtmlPage

_QUESTION = "Are you able to work from the office two days a week?"
_LABEL = f"{_QUESTION} — choose one: Yes / No"


@dataclass
class _Radios(HtmlPage):
    """Radios as real Chrome reports them: one field per button, grouped by name, labelled with the question."""

    questions: dict[str, str] = field(default_factory=dict)  # by group, the first letters of each radio's id

    async def snapshot(self) -> PageSnapshot:
        seen = await super().snapshot()
        fields = tuple(
            item.model_copy(update={
                "kind": "checkbox", "group": group, "label": f"{self.questions[group]} — {item.label}",
                "value": item.value or "false",
            }) if item.kind == "radio" and (group := item.id.split("_")[0]) else item
            for item in seen.fields
        )  # fmt: skip
        return seen.model_copy(update={"fields": fields})


def _radio(field_id: str, label: str) -> str:
    return f'<label for="{field_id}">{label}</label><input id="{field_id}" type="radio" required>'


def _page() -> _Radios:
    certify = '<label for="c">I certify this is true.</label><input id="c" type="checkbox" required>'
    html = _form(_radio("office_y", "Yes"), _radio("office_n", "No"), certify, final=True)
    return _Radios([html], questions={"office": _QUESTION})


def test_an_unanswered_group_is_one_question_with_its_choices() -> None:
    fields = tuple(
        FormField(id=i, label=f"{_QUESTION} — {o}", kind="checkbox", required=True, value="false", group="office")
        for i, o in (("y", "Yes"), ("n", "No"))
    )  # fmt: skip
    route = route_page(PageSnapshot(fields=fields), {}, {})
    assert route.reasons == (f"MISSING:{_LABEL}",)
    assert choices_of(_LABEL) == ["Yes", "No"] and choices_of(_QUESTION) == []


@pytest.mark.parametrize(("answer", "ticked", "left"), [
    ("No", "office_n", "office_y"), ("yes", "office_y", "office_n"),
])
@_sync
async def test_the_owners_saved_answers_are_applied_to_radios_and_checkboxes(
    tmp_path: Path, answer: str, ticked: str, left: str
) -> None:
    rig = _Rig(tmp_path)
    rig.service.answers = rig.repo.answer  # wired this way by `bootstrap`
    first = _page()
    parked = await rig.apply(first)
    missing = [reason.partition(":")[2] for reason in parked.reasons if reason.startswith("MISSING:")]
    assert missing == [_LABEL, "I certify this is true. — choose one: yes / no"]

    company = rig.job.posting.company
    rig.repo.save_answer(company, missing[0], answer)
    rig.repo.save_answer(company, missing[1], "yes")
    page = _page()
    result = await rig.apply(page)

    assert page.values[ticked] == "true" and left not in page.values and page.values["c"] == "true"
    assert not any(reason.startswith("MISSING:") for reason in result.reasons)


def _legal_page(country: str) -> _Radios:
    """Work authorization and sponsorship asked as radio buttons, as many Greenhouse forms do."""
    radios = (_radio(f"{group}_{end}", text) for group in ("auth", "visa") for end, text in (("y", "Yes"), ("n", "No")))
    return _Radios([_form(*radios, final=True)], questions={
        "auth": f"Are you legally authorized to work in {country}?",
        "visa": f"Will you require visa sponsorship to work in {country}?",
    })  # fmt: skip


@_sync
async def test_authorization_radios_are_filled_from_the_confirmed_profile(tmp_path: Path) -> None:
    rig, page = _Rig(tmp_path), _legal_page("Canada")  # the profile confirms: allowed in CA, no sponsorship
    result = await rig.apply(page)

    assert page.values == {"auth_y": "true", "visa_n": "true"}
    assert not any(reason.startswith("MISSING:") for reason in result.reasons) and rig.llm.recorded_requests == []


@_sync
async def test_authorization_radios_for_an_unconfirmed_country_are_left_to_the_owner(tmp_path: Path) -> None:
    rig, page = _Rig(tmp_path), _legal_page("Germany")
    result = await rig.apply(page)

    assert page.values == {} and rig.llm.recorded_requests == []
    assert [r for r in result.reasons if r.startswith("MISSING:")] == [
        "MISSING:Are you legally authorized to work in Germany? — choose one: Yes / No",
        "MISSING:Will you require visa sponsorship to work in Germany? — choose one: Yes / No",
    ]


def test_radio_group_member_is_never_answered_by_code_and_one_choice_answers_the_group(tmp_path: Path) -> None:
    candidate = _Rig(tmp_path).candidate  # the profile confirms: allowed in CA, no sponsorship
    yes, no = (
        FormField(id=o, label=f"Are you authorized to work in Canada? — {o}", kind="checkbox", required=True,
                  value="false", group="q")
        for o in ("Yes", "No")
    )  # fmt: skip
    assert expected(candidate, yes) is None and expected(candidate, no) is None
    assert route_page(PageSnapshot(fields=(yes, no)), {}, {}).route == "park"
    picked = no.model_copy(update={"value": "true"})
    assert route_page(PageSnapshot(fields=(yes, picked)), {}, {}).route == "continue"
