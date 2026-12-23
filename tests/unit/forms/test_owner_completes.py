"""What code cannot answer or a control refuses is left empty and named for the owner at the open form."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

import pytest

from job_automation.forms.application.service import LATER_PAGES
from job_automation.forms.domain.profile_answers import shown_to_owner
from job_automation.forms.ports import PageError, PageErrorCode
from tests.support.forms_rig import _KNOWN, _authorization, _field, _form, _Rig, _select, _sync
from tests.support.html_page import HtmlPage


@dataclass
class _Stubborn(HtmlPage):
    """A page with controls that refuse: an error on filling, or a value that does not stay."""

    raises: dict[str, str] = field(default_factory=dict)
    drops: set[str] = field(default_factory=set)

    async def fill(self, field_id: str, value: str) -> None:
        if field_id in self.raises:
            raise PageError(cast(PageErrorCode, self.raises[field_id]), "fill", field_id)
        if field_id not in self.drops:
            await super().fill(field_id, value)


_CITY = _field("city", "Location (City) *")


@pytest.mark.parametrize("code", ["option_not_found", "option_not_selected", "field_missing"])
@_sync
async def test_a_control_that_refuses_its_value_is_left_to_the_owner(tmp_path: Path, code: str) -> None:
    page = _Stubborn([_form(*_KNOWN, _CITY, final=True)], raises={"city": code})
    assert await _Rig(tmp_path).fill(page) == ("Location (City)",) and set(page.values) == {"fn", "em", "ph"}


@_sync
async def test_a_legal_answer_that_does_not_stay_is_listed_too(tmp_path: Path) -> None:
    asked = "Are you legally authorized to work in Canada?"
    page = _Stubborn([_form(_field("auth", asked), final=True)], drops={"auth"})
    assert await _Rig(tmp_path).fill(page) == (asked,)


@_sync
async def test_the_unrestricted_right_to_work_is_filled_and_shown(tmp_path: Path) -> None:
    asked = "Do you have the unrestricted right to work in the country where this role is located?"
    page = HtmlPage([_form(_select("q", asked, ("Yes", "No"), blank=""), final=True)])
    assert await _Rig(tmp_path).fill(page) == ()
    assert page.values == {"q": "Yes"} and shown_to_owner(asked)


@_sync
async def test_a_broken_page_is_not_the_owners_to_complete(tmp_path: Path) -> None:
    page = _Stubborn([_form(*_KNOWN, _CITY, final=True)], raises={"city": "browser_error"})
    with pytest.raises(PageError) as caught:
        await _Rig(tmp_path).fill(page)
    assert (caught.value.code, caught.value.label, caught.value.kind) == ("browser_error", "Location (City) *", "text")


@pytest.mark.parametrize("question", [
    "What is your current salary?", "I certify this is true.", "Do you consent to us keeping your data?",
    "Are you a citizen?", "Have you ever been refused a visa?", "Do you hold a valid work permit?",
    "Social security number", "Personal website",
])  # fmt: skip
@_sync
async def test_what_only_the_owner_knows_is_left_empty_listed_and_never_sent(tmp_path: Path, question: str) -> None:
    rig = _Rig(tmp_path)
    page = HtmlPage([_form(*_KNOWN, _field("q", question), final=True)])
    assert await rig.fill(page) == (question,)
    assert "q" not in page.values and rig.writer.requests == []


@_sync
async def test_eeo_is_declined_when_the_form_offers_it_and_left_empty_otherwise(tmp_path: Path) -> None:
    page = HtmlPage([_form(
        _select("g", "Gender", ("Woman", "Man", "Decline to answer"), blank="Select"),
        _select("v", "Veteran status", ("Yes", "No"), blank="Select"), final=True,
    )])  # fmt: skip
    assert await _Rig(tmp_path).fill(page) == ("Veteran status",) and page.values == {"g": "Decline to answer"}


@_sync
async def test_a_page_with_an_empty_required_question_is_handed_over_where_it_stands(tmp_path: Path) -> None:
    page = HtmlPage([_form(*_KNOWN, _field("p", "What was your last salary?")), _form(*_KNOWN, final=True)])
    assert await _Rig(tmp_path).fill(page) == ("What was your last salary?", LATER_PAGES)
    assert page.advanced == 0


@_sync
async def test_the_list_names_an_unticked_box_a_missing_file_and_a_field_marked_wrong(tmp_path: Path) -> None:
    rig = _Rig(tmp_path)
    rig.confirm(_authorization("CA", False, True))
    box = "Are you authorized to work in Canada without sponsorship?"
    page = HtmlPage([_form(
        _field("c", box, typ="checkbox"), _field("t", "Transcript", typ="file"), _field("ph", "Phone", bad=True),
        final=True,
    )])  # fmt: skip
    assert await rig.fill(page) == (box, "Transcript", "Phone")


@_sync
async def test_a_form_that_is_drawn_anew_while_loading_still_gets_both_files(tmp_path: Path) -> None:
    class Redrawn(HtmlPage):
        tries = 0

        async def upload(self, field_id: str, path: str) -> None:
            self.tries += 1
            if self.tries == 1:
                raise PageError("field_missing", "upload", field_id)
            await super().upload(field_id, path)

    page = Redrawn([_form(*_KNOWN, _field("r", "Resume", typ="file"), _field("c", "Cover letter", typ="file"),
                          final=True)])  # fmt: skip
    assert await _Rig(tmp_path).fill(page) == () and page.tries == 3
