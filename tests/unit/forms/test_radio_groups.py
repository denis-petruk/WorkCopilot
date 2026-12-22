"""A required radio group or checkbox is one question with its choices, and the owner's answer reaches the form."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest

from job_automation.forms.domain.fill import choices_of, route_page
from job_automation.forms.domain.page import FormField, PageSnapshot
from tests.support.forms_rig import _form, _Rig, _sync
from tests.support.html_page import HtmlPage
from tests.support.sample_data import make_pair

_QUESTION = "Are you able to work from the office two days a week?"
_LABEL = f"{_QUESTION} — choose one: Yes / No"


@dataclass
class _Radios(HtmlPage):
    """Radios as real Chrome reports them: one field per button, grouped by name, labelled with the question."""

    async def snapshot(self) -> PageSnapshot:
        seen = await super().snapshot()
        fields = tuple(
            field.model_copy(update={
                "kind": "checkbox", "group": "office", "label": f"{_QUESTION} — {field.label}",
                "value": field.value or "false",
            }) if field.kind == "radio" else field
            for field in seen.fields
        )  # fmt: skip
        return seen.model_copy(update={"fields": fields})


def _page() -> _Radios:
    return _Radios([_form(
        '<label for="y">Yes</label><input id="y" type="radio" name="office" required>',
        '<label for="n">No</label><input id="n" type="radio" name="office" required>',
        '<label for="c">I certify this is true.</label><input id="c" type="checkbox" required>',
        final=True,
    )])  # fmt: skip


def test_an_unanswered_group_is_one_question_with_its_choices() -> None:
    fields = tuple(
        FormField(id=i, label=f"{_QUESTION} — {o}", kind="checkbox", required=True, value="false", group="office")
        for i, o in (("y", "Yes"), ("n", "No"))
    )  # fmt: skip
    route = route_page(PageSnapshot(fields=fields), {}, {})
    assert route.reasons == (f"MISSING:{_LABEL}",)
    assert choices_of(_LABEL) == ["Yes", "No"] and choices_of(_QUESTION) == []


@_sync
@pytest.mark.parametrize(("answer", "ticked", "left"), [("No", "n", "y"), ("yes", "y", "n")])
async def test_the_owners_saved_answers_are_applied_to_radios_and_checkboxes(
    tmp_path: Path, answer: str, ticked: str, left: str
) -> None:
    rig = _Rig(tmp_path)
    rig.service.answers = rig.repo.answer  # wired this way by `bootstrap`
    first = _page()
    parked = await rig.service.apply(rig.job, make_pair("job-0"), first, "/tmp/resume.pdf")
    missing = [reason.partition(":")[2] for reason in parked.reasons if reason.startswith("MISSING:")]
    assert missing == [_LABEL, "I certify this is true. — choose one: yes / no"]

    company = rig.job.posting.company
    rig.repo.save_answer(company, missing[0], answer)
    rig.repo.save_answer(company, missing[1], "yes")
    page = _page()
    result = await rig.service.apply(rig.job, make_pair("job-0"), page, "/tmp/resume.pdf")

    assert page.values[ticked] == "true" and left not in page.values and page.values["c"] == "true"
    assert not any(reason.startswith("MISSING:") for reason in result.reasons)


def _legal_page(country: str) -> _Radios:
    """Work authorization and sponsorship asked as radio buttons, as many Greenhouse forms do."""

    @dataclass
    class _Legal(_Radios):
        async def snapshot(self) -> PageSnapshot:
            seen = await HtmlPage.snapshot(self)
            questions = {
                "auth": f"Are you legally authorized to work in {country}?",
                "visa": f"Will you require visa sponsorship to work in {country}?",
            }
            fields = tuple(
                field.model_copy(update={
                    "kind": "checkbox", "group": field.id[:4], "value": field.value or "false",
                    "label": f"{questions[field.id[:4]]} — {field.label}",
                })
                for field in seen.fields
            )  # fmt: skip
            return seen.model_copy(update={"fields": fields})

    return _Legal([_form(
        '<label for="auth_y">Yes</label><input id="auth_y" type="radio" name="auth" required>',
        '<label for="auth_n">No</label><input id="auth_n" type="radio" name="auth" required>',
        '<label for="visa_y">Yes</label><input id="visa_y" type="radio" name="visa" required>',
        '<label for="visa_n">No</label><input id="visa_n" type="radio" name="visa" required>',
        final=True,
    )])  # fmt: skip


@_sync
async def test_authorization_radios_are_filled_from_the_confirmed_profile(tmp_path: Path) -> None:
    rig, page = _Rig(tmp_path), _legal_page("Canada")  # the profile confirms: allowed in CA, no sponsorship
    result = await rig.service.apply(rig.job, make_pair("job-0"), page, "/tmp/resume.pdf")

    assert page.values == {"auth_y": "true", "visa_n": "true"}
    assert not any(reason.startswith("MISSING:") for reason in result.reasons) and rig.llm.recorded_requests == []


@_sync
async def test_authorization_radios_for_an_unconfirmed_country_are_left_to_the_owner(tmp_path: Path) -> None:
    rig, page = _Rig(tmp_path), _legal_page("Germany")
    result = await rig.service.apply(rig.job, make_pair("job-0"), page, "/tmp/resume.pdf")

    assert page.values == {} and rig.llm.recorded_requests == []
    assert [r for r in result.reasons if r.startswith("MISSING:")] == [
        "MISSING:Are you legally authorized to work in Germany? — choose one: Yes / No",
        "MISSING:Will you require visa sponsorship to work in Germany? — choose one: Yes / No",
    ]
