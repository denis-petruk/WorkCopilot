"""Fail-closed legal answers through fill_page (S34-03)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from job_automation.candidate.domain.models import ApplicationProfile, WorkAuthorization
from job_automation.forms.domain.profile_answers import PostingContext
from tests.support.forms_rig import _form, _Rig, _sync
from tests.support.html_page import HtmlPage

_YN = ("Yes", "No")
_DESC = ("I will require sponsorship now or in the future", "I will not require sponsorship")


def _select(field_id: str, label: str, options: Sequence[str], *, req: bool = True) -> str:
    opts = "".join(f'<option value="{o}">{o}</option>' for o in options)
    return f'<label for="{field_id}">{label}</label><select id="{field_id}"{" required" if req else ""}>{opts}</select>'


async def _values(page: HtmlPage) -> dict[str, str]:
    return {f.id: f.value for f in (await page.snapshot()).fields}


def _posting(country: str) -> PostingContext:
    return PostingContext(employer="Acme", title="Engineer", country=country, source=None, summary="")


def _sponsorship_questions() -> HtmlPage:
    return HtmlPage(
        [
            _form(
                _select("s1", "Will you require sponsorship to work in the US?", _YN),
                _select("s2", "Sponsorship requirement for employment in the US", _DESC),
                _select("w1", "Are you authorized to work in the US?", _YN),
            )
        ]
    )


@_sync
async def test_a_country_without_a_confirmed_entry_is_left_to_the_user(tmp_path: Path) -> None:
    """S34-03"""
    rig = _Rig(tmp_path, posting=_posting("US"))
    page = _sponsorship_questions()
    route = await rig.service.fill_page(rig.job, page, rig.posting)
    assert page.filled == [] and rig.llm.dispatched_calls == 0
    assert route.route == "park" and len(route.reasons) == 3 and all(r.startswith("MISSING:") for r in route.reasons)


@_sync
async def test_unauthorized_country_requires_sponsorship(tmp_path: Path) -> None:
    """S34-03"""
    rig = _Rig(tmp_path, posting=_posting("US"))
    _only(rig, country_code="US", authorized=False, requires_sponsorship=True)
    page = _sponsorship_questions()
    route = await rig.service.fill_page(rig.job, page, rig.posting)
    assert await _values(page) == {"s1": "Yes", "s2": _DESC[0], "w1": "No"}
    assert route.route == "continue" and rig.llm.dispatched_calls == 0


@_sync
async def test_authorized_country_no_sponsorship(tmp_path: Path) -> None:
    """S34-03"""
    rig = _Rig(tmp_path, posting=_posting("CA"))
    page = HtmlPage(
        [
            _form(
                _select("s1", "Do you require sponsorship?", _YN),
                _select("w1", "Are you legally authorized to work?", _YN),
            )
        ]
    )
    await rig.service.fill_page(rig.job, page, rig.posting)
    assert await _values(page) == {"s1": "No", "w1": "Yes"}


@_sync
async def test_ambiguous_sponsorship_options_are_left_to_the_owner(tmp_path: Path) -> None:
    """S34-03"""
    rig = _Rig(tmp_path, posting=_posting("US"))
    _only(rig, country_code="US", authorized=True, requires_sponsorship=False)
    page = HtmlPage([_form(_select("s1", "Do you require sponsorship?", ("Option A", "Option B")))])
    route = await rig.service.fill_page(rig.job, page, rig.posting)
    assert page.filled == [] and rig.llm.dispatched_calls == 0
    assert route.route == "park"
    assert route.reasons == ("MISSING:Do you require sponsorship? — choose one: Option A / Option B",)


@_sync
async def test_no_profile_parks_legal_fields(tmp_path: Path) -> None:
    """S34-03"""
    rig = _Rig(tmp_path, posting=_posting("US"))
    rig.candidate = rig.candidate.model_copy(update={"application_profile": ApplicationProfile()})
    page = HtmlPage(
        [
            _form(
                _select("s1", "Do you require sponsorship?", _YN),
                _select("w1", "Are you authorized to work in the US?", _YN),
            )
        ]
    )
    route = await rig.service.fill_page(rig.job, page, rig.posting)
    assert page.filled == [] and rig.llm.dispatched_calls == 0
    assert route.route == "park"
    assert route.reasons == ("MISSING:Do you require sponsorship?", "MISSING:Are you authorized to work in the US?")


def _only(rig: _Rig, **facts: object) -> None:
    entry = WorkAuthorization.model_validate(
        {"country_code": "CA", "confirmed_at": datetime(2026, 12, 18, tzinfo=UTC), **facts}
    )
    rig.candidate = rig.candidate.model_copy(
        update={"application_profile": ApplicationProfile(work_authorizations=[entry])}
    )


@_sync
async def test_a_resume_default_answers_nothing_until_the_owner_confirms_it(tmp_path: Path) -> None:
    """S44B-01, tightened: the résumé country is a suggestion only."""
    rig = _Rig(tmp_path, posting=_posting("CA"))
    _only(rig, authorized=True, requires_sponsorship=False, source="resume_default")
    page = HtmlPage(
        [
            _form(
                _select("s1", "Will you now or in the future require sponsorship?", _YN),
                _select("w1", "Are you legally authorized to work in the country where this job is located?", _YN),
            )
        ]
    )
    route = await rig.service.fill_page(rig.job, page, rig.posting)
    assert page.filled == [] and route.route == "park" and len(route.reasons) == 2
    assert rig.llm.dispatched_calls == 0


@_sync
async def test_unauthorized_override_answers_negative(tmp_path: Path) -> None:
    """S44B-02"""
    rig = _Rig(tmp_path, posting=_posting("CA"))
    _only(rig, authorized=False, requires_sponsorship=True)
    # A label naming no country reaches the posting-country resolver, which once answered "Yes" for any entry.
    page = HtmlPage([_form(_select("w1", "Are you legally authorized to work in the country of this role?", _YN))])
    await rig.service.fill_page(rig.job, page, rig.posting)
    assert await _values(page) == {"w1": "No"}
    assert rig.llm.dispatched_calls == 0
