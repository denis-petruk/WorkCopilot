"""Pay questions: the model reads the posted range or estimates; code takes one plausible amount."""

from __future__ import annotations

from pathlib import Path

import pytest

from job_automation.forms.domain.pay import is_pay_expectation, pay_amount
from tests.support.forms_rig import _KNOWN, _field, _form, _Rig, _select, _sync
from tests.support.html_page import HtmlPage

_BAND = "Within the band? Are your salary expectations for this role within the posted salary band (if applicable)?"
_EXPECT = "What are your salary expectations (annually)?"


@pytest.mark.parametrize(("label", "expectation"), [
    (_EXPECT, True), (_BAND, True), ("Desired compensation", True),
    ("What are your current salary expectations?", True), ("Are you comfortable with the posted pay range?", True),
    ("What is your current salary?", False), ("Minimum salary you would accept", False),
    ("Expected hourly pay rate", False), ("Are your expectations above the salary range?", False),
    ("I certify that I have read the pay range", False),
])  # fmt: skip
def test_only_what_the_applicant_wants_to_earn_is_answered(label: str, expectation: bool) -> None:
    assert is_pay_expectation(label) is expectation


@pytest.mark.parametrize(("said", "typed"), [
    ("$115,000 CAD", "$115,000 CAD"), ("115000", "115,000"), ("2,400,000 INR", "2,400,000 INR"),
    ("€70,000 EUR", "70,000 EUR"),
    ("120k CAD", "$120,000 CAD"),
    ("$100,000 - $120,000", ""), ("Negotiable", ""), ("$55 per hour", ""), ("$9,000,000 CAD", ""),
])  # fmt: skip
def test_an_estimate_is_one_yearly_amount_or_nothing(said: str, typed: str) -> None:
    assert pay_amount(said) == typed


def _posted(rig: _Rig, text: str) -> None:
    rig.job = rig.job.model_copy(update={"text": text})


@pytest.mark.parametrize(("said", "left"), [("$115,000 CAD", ()), ("It depends", (_EXPECT,))])
@_sync
async def test_the_model_is_told_whose_range_to_read_and_one_amount_is_taken(
    tmp_path: Path, said: str, left: tuple[str, ...]
) -> None:
    rig = _Rig(tmp_path, answers={"e": said})
    page = HtmlPage([_form(*_KNOWN, _field("e", _EXPECT), final=True)])
    assert await rig.fill(page) == left
    (request,) = rig.writer.requests
    assert "Toronto" in request.home and request.posting_text  # whose range to read, and where it stands


@_sync
async def test_the_model_picks_the_option_from_the_posted_range(tmp_path: Path) -> None:
    rig = _Rig(tmp_path, answers={"e": "$160k+"})
    _posted(rig, "$130,000 — $175,000 CAD")
    page = HtmlPage([_form(*_KNOWN, _select("e", _EXPECT, ("Under $160k", "$160k+"), blank=""), final=True)])
    assert await rig.fill(page) == () and page.values["e"] == "$160k+"
    assert "$175,000 CAD" in rig.writer.requests[0].posting_text
