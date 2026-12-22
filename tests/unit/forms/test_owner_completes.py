"""A field code cannot fill does not end the posting: the open form goes to the owner with a plain list."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from job_automation.forms.application.service import LATER_PAGES, FillStep
from job_automation.forms.application.toolbox import FormToolbox
from job_automation.forms.ports import PageError, PageErrorCode
from tests.support.forms_rig import _Rig, _sync
from tests.support.html_page import HtmlPage
from tests.support.sample_data import make_pair

_AUTHORIZED = "Are you legally authorized to work in Canada?"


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


def _page(*extra: str, final: bool = True, **refusing: object) -> _Stubborn:
    def box(i: str, label: str) -> str:
        return f'<label for="{i}">{label}</label><input id="{i}" type="text" required>'

    inputs = [box("fn", "First name *"), box("em", "Email *"), box("city", "Location (City) *"), *extra]
    html = f"<form{' data-final' if final else ''}>{''.join(inputs)}</form>"
    return _Stubborn([html], **refusing)  # type: ignore[arg-type]  # raises or drops


async def _fill(rig: _Rig, page: _Stubborn) -> FillStep:
    rig.service.hand_over = True  # as `auto` and the web page wire it
    return await rig.service.fill(page, rig.job, make_pair("job-0"), None, resume_path="r.pdf")


@_sync
async def test_a_city_that_cannot_be_chosen_is_left_to_the_owner_on_the_open_form(tmp_path: Path) -> None:
    for code in ("option_not_found", "option_not_selected", "field_missing"):
        rig = _Rig(tmp_path / code)
        page = _page(raises={"city": code})

        step = await _fill(rig, page)

        assert (step.status, step.manual) == ("review", ("Location (City)",))
        assert set(page.values) == {"fn", "em"} and page.clicks == 0 and rig.repo.parked("job-0") is None


@_sync
async def test_a_page_that_cannot_be_left_is_handed_over_where_it_stands(tmp_path: Path) -> None:
    rig = _Rig(tmp_path)
    page = _page(final=False, raises={"city": "option_not_found"})

    step = await _fill(rig, page)

    assert (step.status, step.manual) == ("review", ("Location (City)", LATER_PAGES)) and page.advanced == 0


@_sync
async def test_a_confirmed_legal_answer_the_control_refuses_is_listed_too(tmp_path: Path) -> None:
    rig = _Rig(tmp_path)
    box = f'<label for="auth">{_AUTHORIZED}</label><input id="auth" type="text" required>'
    page = _page(box, drops={"auth"})

    step = await _fill(rig, page)

    assert (step.status, step.manual) == ("review", (_AUTHORIZED,))


@_sync
async def test_an_unanswered_legal_question_still_parks_for_the_owner(tmp_path: Path) -> None:
    rig = _Rig(tmp_path)
    box = '<label for="visa">Have you ever been refused a visa?</label><input id="visa" type="text" required>'
    page = _page(box, raises={"city": "option_not_found"})

    step = await _fill(rig, page)

    assert step.status == "parked" and step.reasons == ("MISSING:Have you ever been refused a visa?",)


@_sync
async def test_another_page_failure_still_stops(tmp_path: Path) -> None:
    rig = _Rig(tmp_path)
    try:
        await _fill(rig, _page(raises={"city": "browser_error"}))
    except PageError as exc:
        assert exc.code == "browser_error"
    else:
        raise AssertionError("a broken page is not the owner's to complete")


@_sync
async def test_a_control_the_model_picks_and_cannot_be_filled_is_left_to_the_owner(tmp_path: Path) -> None:
    page = _page('<label for="why">Why us?</label><input id="why" type="text" required>')
    page.raises = {"why": "field_missing"}
    toolbox = FormToolbox(site="s", page=page, candidate=_Rig(tmp_path).candidate, hand_over=True)

    result = await toolbox.fill_form_fields({"why": "Because of the work."})

    assert result == {"filled": [], "refused": {"why": "left_to_owner"}} and toolbox.unfillable == {"why"}


@_sync
async def test_without_an_owner_at_the_browser_the_failure_is_still_raised(tmp_path: Path) -> None:
    rig = _Rig(tmp_path)
    page = _page(raises={"city": "option_not_found"})
    try:
        await rig.service.fill(page, rig.job, make_pair("job-0"), None, resume_path="r.pdf")
    except PageError as exc:
        assert exc.code == "option_not_found"
    else:
        raise AssertionError("a bounded run parks the posting and records it in the diary")
