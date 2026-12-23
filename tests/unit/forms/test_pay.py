"""Pay questions: the top of the posted range for the applicant's country, else one amount the model estimates."""

from __future__ import annotations

from pathlib import Path

import pytest

from job_automation.forms.domain.pay import is_pay_expectation, pay_amount, top_of_range
from tests.support.forms_rig import _KNOWN, _field, _form, _Rig, _select, _sync
from tests.support.html_page import HtmlPage

_BAND = "Within the band? Are your salary expectations for this role within the posted salary band (if applicable)?"
_EXPECT = "What are your salary expectations (annually)?"


@pytest.mark.parametrize(("posting", "top"), [
    ("$130,000 — $175,000 CAD\n$155,000 — $215,000 USD\n$150,000 — $205,000 USD", "$175,000 CAD"),
    ("$113,645 - $191,000 for the US and $106,675 - $138,050 for Canada.", "$138,050 CAD"),
    ("between CA$125,280 - CA$210,600/year, with an expected On Target Earnings (OTE) between CA$139,200 - CA$234,000",
     "$210,600 CAD"),
    ("Base pay range per year: $101,000 - $175,000", "$175,000 CAD"), ("CAD 123,000–140,000", "$140,000 CAD"),
    ("Pay: $120k - $150k CAD", "$150,000 CAD"),
    ("The US base salary range is $130,000-$175,000.", ""), ("$128,100 — $223,600 USD", ""),
    ("CAD $46 - CAD $53 per hour", ""), ("between 100,000 and 175,000 developers", ""), ("€60,000 - €80,000", ""),
])  # fmt: skip
def test_the_top_is_the_yearly_base_pay_posted_for_canada(posting: str, top: str) -> None:
    assert top_of_range(posting, "CA") == top


def test_a_country_without_a_known_dollar_has_no_top() -> None:
    assert top_of_range("$100,000 - $120,000", None) == top_of_range("$100,000 - $120,000", "AU") == ""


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
    ("$115,000 CAD", "$115,000 CAD"), ("115000", "$115,000"), ("€70,000 EUR", "70,000 EUR"),
    ("120k CAD", "$120,000 CAD"),
    ("$100,000 - $120,000", ""), ("Negotiable", ""), ("$55 per hour", ""), ("$9,000,000 CAD", ""),
])  # fmt: skip
def test_an_estimate_is_one_yearly_amount_or_nothing(said: str, typed: str) -> None:
    assert pay_amount(said) == typed


def _posted(rig: _Rig, text: str) -> None:
    rig.job = rig.job.model_copy(update={"text": text})


@_sync
async def test_code_types_the_posted_top_without_a_model(tmp_path: Path) -> None:
    rig = _Rig(tmp_path)
    _posted(rig, "$130,000 — $175,000 CAD")
    page = HtmlPage([_form(*_KNOWN, _field("e", _EXPECT), final=True)])
    assert await rig.fill(page) == () and rig.writer.requests == []
    assert page.values["e"] == "$175,000 CAD"


@pytest.mark.parametrize(("said", "left"), [("$115,000 CAD", ()), ("It depends", (_EXPECT,))])
@_sync
async def test_without_a_range_the_small_model_estimates_the_median(
    tmp_path: Path, said: str, left: tuple[str, ...]
) -> None:
    rig = _Rig(tmp_path, answers={"e": said})
    page = HtmlPage([_form(*_KNOWN, _field("e", _EXPECT), final=True)])
    assert await rig.fill(page) == left
    (request,) = rig.writer.requests
    assert "median" in request.pay and "Toronto" in request.pay and not request.hard


@_sync
async def test_the_model_picks_the_option_that_holds_the_top(tmp_path: Path) -> None:
    rig = _Rig(tmp_path, answers={"e": "$160k+"})
    _posted(rig, "$130,000 — $175,000 CAD")
    page = HtmlPage([_form(*_KNOWN, _select("e", _EXPECT, ("Under $160k", "$160k+"), blank=""), final=True)])
    assert await rig.fill(page) == () and page.values["e"] == "$160k+"
    assert "$175,000 CAD" in rig.writer.requests[0].pay
