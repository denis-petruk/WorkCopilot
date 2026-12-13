"""S31-03: the FormService step API (fill / submit with a cursor) that the run graph drives; `apply` stays a facade."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from job_automation.benchmarks.forms import HtmlPage, make_pair
from job_automation.forms.application.service import FillStep, FormCursor, SubmitStep
from tests.support.forms_rig import _KNOWN, _field, _form, _Rig, _sync

_RC = '<iframe src="https://www.google.com/recaptcha/api2/anchor"></iframe>'


@pytest.fixture
def rig(tmp_path: Path) -> _Rig:
    return _Rig(tmp_path)


def _captcha_pages() -> list[str]:
    return [_form(*_KNOWN), _form(*_KNOWN, extra=_RC), _form(*_KNOWN, final=True)]


@_sync
async def test_fill_stops_at_captcha_with_cursor(rig: _Rig) -> None:
    """S31-03"""
    page = HtmlPage(_captcha_pages(), progress=("success",))
    step = await rig.service.fill(page, rig.job, make_pair("job-0"), None, resume_path="r.docx")
    assert isinstance(step, FillStep) and step.status == "captcha" and rig.pauses == []
    assert step.cursor == FormCursor("job-0", 1, (0,), "captcha", None, uploaded=False, letter_sent=False)
    assert page.index == 1 and page.advanced == 1 and page.filled == ["fn", "em", "ph"]


@_sync
async def test_fill_resume_cursor_no_refill(rig: _Rig) -> None:
    """S31-03: pages already filled are not filled again after the CAPTCHA clears."""
    page = HtmlPage(_captcha_pages(), progress=("success",))
    pair = make_pair("job-0")
    first = await rig.service.fill(page, rig.job, pair, None, resume_path="r.docx")
    assert await page.captcha_status() == "success"  # the owner solved it; same page object continues
    second = await rig.service.fill(page, rig.job, pair, first.cursor, resume_path="r.docx")
    assert second.status == "review" and second.cursor.phase == "review"
    assert second.cursor.filled_pages == (0, 2) and second.cursor.page_index == 2
    assert page.filled == ["fn", "em", "ph", "fn", "em", "ph"] and page.advanced == 1


@_sync
async def test_recheck_refills_current_page_once(rig: _Rig) -> None:
    """S31-03"""
    page = HtmlPage([_form(*_KNOWN, final=True)])
    pair = make_pair("job-0")
    first = await rig.service.fill(page, rig.job, pair, None, resume_path="r.docx")
    assert first.status == "review" and page.filled == ["fn", "em", "ph"]
    page.values["em"] = "owner-edit@example.test"
    again = await rig.service.fill(page, rig.job, pair, first.cursor, resume_path="r.docx", recheck=True)
    assert again.status == "review" and page.filled == ["fn", "em", "ph", "em"] and page.advanced == 0
    assert again.cursor.page_index == first.cursor.page_index


@_sync
async def test_fill_final_page_without_review_is_auto_submit(rig: _Rig) -> None:
    """S31-03"""
    rig.gate.set_review(False)
    page = HtmlPage([_form(*_KNOWN, final=True)])
    step = await rig.service.fill(page, rig.job, make_pair("job-0"), None, resume_path="r.docx")
    assert step.status == "auto_submit" and page.clicks == 0


@_sync
async def test_fill_parks_on_missing_fact_with_reasons(rig: _Rig) -> None:
    """S31-03"""
    page = HtmlPage([_form(_field("ss", "Social security number"), *_KNOWN)])
    step = await rig.service.fill(page, rig.job, make_pair("job-0"), None, resume_path="r.docx")
    assert step.status == "parked" and step.reasons == ("MISSING:Social security number",)
    assert rig.repo.parked("job-0") is not None


@_sync
async def test_submit_clicks_once(rig: _Rig) -> None:
    """S31-03: grant, dispatch, one click, confirm; a second submit is blocked by the attempt record."""
    page = HtmlPage([_form(*_KNOWN, final=True)])
    first = await rig.service.fill(page, rig.job, make_pair("job-0"), None, resume_path="r.docx")
    approved = replace(first.cursor, phase="submitting")  # the owner approved the review
    done = await rig.service.submit(page, approved)
    assert isinstance(done, SubmitStep) and done.status == "applied" and page.clicks == 1
    assert rig.gate.applied("job-0") is True
    replay = await rig.service.submit(page, approved)
    assert (replay.status, replay.reasons) == ("blocked", ("NOT_AUTHORIZED",)) and page.clicks == 1


@_sync
async def test_submit_without_owner_approval_is_blocked(rig: _Rig) -> None:
    """G5: a cursor still in review (no approval) is refused with 0 clicks; only phase submitting clicks, once."""
    page = HtmlPage([_form(*_KNOWN, final=True)])
    first = await rig.service.fill(page, rig.job, make_pair("job-0"), None, resume_path="r.docx")
    assert first.status == "review" and first.cursor.phase == "review"
    refused = await rig.service.submit(page, first.cursor)
    assert (refused.status, refused.reasons) == ("blocked", ("NOT_AUTHORIZED",)) and page.clicks == 0
    assert rig.gate.applied("job-0") is False
    assert rig.repo.attempt("job-0") is None  # no attempt row was persisted either
    approved = replace(first.cursor, phase="submitting")
    done = await rig.service.submit(page, approved)
    assert done.status == "applied" and page.clicks == 1
    assert (await rig.service.submit(page, approved)).status == "blocked" and page.clicks == 1


@_sync
async def test_submit_unconfirmed_is_not_applied(rig: _Rig) -> None:
    """S31-03"""
    page = HtmlPage([_form(*_KNOWN, final=True)], confirms=False)
    first = await rig.service.fill(page, rig.job, make_pair("job-0"), None, resume_path="r.docx")
    done = await rig.service.submit(page, replace(first.cursor, phase="submitting"))
    assert done.status == "unconfirmed" and rig.gate.applied("job-0") is False
