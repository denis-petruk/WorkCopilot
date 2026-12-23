"""A radio group is one question: code ticks the button the confirmed answer names, or lists the question once."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from job_automation.forms.domain.fill import still_empty
from job_automation.forms.domain.page import FormField, PageSnapshot
from tests.support.forms_rig import _form, _Rig, _sync
from tests.support.html_page import HtmlPage

_QUESTION = "Are you able to work from the office two days a week?"
_RELOCATE = "Are you willing to relocate?"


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


def _page(**questions: str) -> _Radios:
    buttons = (
        f'<label for="{group}_{end}">{text}</label><input id="{group}_{end}" type="radio" required>'
        for group in questions for end, text in (("y", "Yes"), ("n", "No"))
    )  # fmt: skip
    return _Radios([_form(*buttons, final=True)], questions=questions)


def _legal(country: str) -> _Radios:
    return _page(
        auth=f"Are you legally authorized to work in {country}?",
        visa=f"Will you require visa sponsorship to work in {country}?",
    )


@_sync
async def test_authorization_radios_are_filled_from_the_confirmed_profile(tmp_path: Path) -> None:
    rig, page = _Rig(tmp_path), _legal("Canada")  # the profile confirms: allowed in CA, no sponsorship
    assert await rig.fill(page) == () and page.values == {"auth_y": "true", "visa_n": "true"}


@_sync
async def test_radios_without_a_confirmed_answer_are_listed_once_each(tmp_path: Path) -> None:
    rig, page = _Rig(tmp_path), _legal("Germany")
    assert await rig.fill(page) == tuple(page.questions.values()) and page.values == {}
    page = _page(office=_QUESTION)
    assert await rig.fill(page) == (_QUESTION,) and page.values == {} and rig.writer.requests == []


@_sync
async def test_a_saved_general_answer_ticks_its_own_button(tmp_path: Path) -> None:
    rig, page = _Rig(tmp_path), _page(move=_RELOCATE)
    rig.repo.save_answer("Example Corp", _RELOCATE, "no")
    assert await rig.fill(page) == () and page.values == {"move_n": "true"}


def test_a_legal_button_the_site_ticked_itself_is_still_the_owners() -> None:
    yes, no = (
        FormField(id=o, label=f"Are you authorized to work in Canada? — {o}", kind="checkbox", required=True,
                  value=value, group="q")
        for o, value in (("Yes", "true"), ("No", "false"))
    )  # fmt: skip
    asked = ("Are you authorized to work in Canada?",)
    assert still_empty((yes, no), {}) == asked
    assert still_empty((yes, no), {"Yes": "true"}) == ()
