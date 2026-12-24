"""Filling the page, uploads, CAPTCHA, sign-in pages, on synthetic pages."""

from __future__ import annotations

from pathlib import Path

import pytest

from job_automation.candidate.domain.models import Education
from job_automation.forms.application.service import CAPTCHA, FormUnusable
from job_automation.forms.domain.page import FormField, PageSnapshot, detect_challenge
from job_automation.forms.ports import PageError
from tests.support.forms_rig import _KNOWN, _field, _form, _Rig, _select, _sync, _values
from tests.support.html_page import HtmlPage

_RC = '<iframe src="https://www.google.com/recaptcha/api2/anchor"></iframe>'


@pytest.fixture
def rig(tmp_path: Path) -> _Rig:
    return _Rig(tmp_path)


@_sync
async def test_contact_values_fill_the_page_with_no_model_call(rig: _Rig) -> None:
    page = HtmlPage([_form(*_KNOWN, _field("ct", "City"))])
    assert await rig.fill(page) == () and rig.writer.requests == []
    assert await _values(page) == {"fn": "Mina", "em": "mina@example.test", "ph": "555-0100", "ct": "Toronto"}


@_sync
async def test_the_site_filling_from_the_resume_is_corrected(rig: _Rig) -> None:
    page = HtmlPage(
        [_form(_field("rs", "Resume", typ="file"), *_KNOWN, final=True)], autofill={"em": "stale@example.test"}
    )
    assert await rig.fill(page) == ()
    assert (await _values(page))["em"] == "mina@example.test" and (await _values(page))["rs"] == "resume.pdf"


@_sync
async def test_each_document_goes_to_its_own_box(rig: _Rig) -> None:
    page = HtmlPage([_form(_field("letter", "Cover letter", typ="file", req=False), *_KNOWN, final=True)])
    await rig.fill(page)
    assert (await _values(page))["letter"] == "letter.pdf"
    two = HtmlPage([_form(_field("a", "Resume", typ="file"), _field("b", "CV", typ="file"), final=True)])
    assert await rig.fill(two) == ("Resume", "CV") and two.values == {}  # two boxes ask for it: the owner's to tell


@_sync
async def test_a_question_that_an_answer_opens_is_answered_too(rig: _Rig) -> None:
    class Growing(HtmlPage):
        async def snapshot(self) -> PageSnapshot:
            seen = await super().snapshot()
            more = (FormField(id="late", label="Last name", required=True, value=self.values.get("late", "")),)
            return seen.model_copy(update={"fields": seen.fields + more}) if self.values.get("fn") else seen

    page = Growing([_form(*_KNOWN, final=True)])
    assert await rig.fill(page) == () and page.values["late"] == rig.candidate.personal_info.last_name


_SCHOOLS = [
    Education(institution="Zorin Lyceum", program="Secondary Education", start_date="2019", end_date="2021"),
    Education(institution="Example College", program="Programming", start_date="2022-09", end_date="2024-04"),
]


@pytest.mark.parametrize(("listed", "school"), [("Example College", "Example College"), ("Zorin Lyceum", "Other")])
@_sync
async def test_the_latest_school_and_its_dates_are_filled_in(rig: _Rig, listed: str, school: str) -> None:
    class Listed(HtmlPage):
        async def fill(self, field_id: str, value: str) -> None:
            if field_id == "sc" and value not in (listed, "Other"):
                raise PageError("option_not_found", "fill", field_id)
            await super().fill(field_id, value)

    rig.candidate = rig.candidate.model_copy(update={"education": _SCHOOLS})
    page = Listed([_form(
        *_KNOWN, _select("sc", "School", [listed, "Other"], blank="Select..."),
        _select("sm", "Start date month", ["April", "September"], blank="Select..."), _field("sy", "Start date year"),
        _select("em2", "End date month", ["April", "September"], blank="Select..."), _field("ey", "End date year"),
        final=True,
    )])  # fmt: skip
    assert await rig.fill(page) == () and rig.writer.requests == []
    filled = await _values(page)
    assert [filled[i] for i in ("sc", "sm", "sy", "em2", "ey")] == [school, "September", "2022", "April", "2024"]


@_sync
async def test_answers_lost_when_the_site_draws_the_form_anew_are_typed_again(rig: _Rig) -> None:
    class Redrawn(HtmlPage):
        lost = False

        async def snapshot(self) -> PageSnapshot:
            if self.values.get("why") and not self.lost:  # the uploaded résumé has arrived
                self.lost = True
                del self.values["why"]
            return await super().snapshot()

    page = Redrawn([_form(*_KNOWN, _field("why", "Why do you want this job?"), final=True)])
    assert await rig.fill(page) == () and page.lost
    assert (await _values(page))["why"] == "Drafted text."


@_sync
async def test_a_captcha_on_a_form_goes_to_the_owner_with_the_page_filled(rig: _Rig) -> None:
    page = HtmlPage([_form(*_KNOWN, extra=_RC)])
    assert await rig.fill(page) == (CAPTCHA,) and page.values["fn"] == "Mina"


@pytest.mark.parametrize(("html", "reason"), [
    ('<div id="cf-challenge">Checking your browser</div>', "CAPTCHA_BLOCKED"),
    (_form(_field("em", "Email"), _field("pw", "Password", typ="password"), auth=True), "ACCOUNT_REQUIRED"),
])  # fmt: skip
@_sync
async def test_a_page_behind_a_check_or_a_sign_in_is_left_untouched(rig: _Rig, html: str, reason: str) -> None:
    page = HtmlPage([html])
    with pytest.raises(FormUnusable) as caught:
        await rig.fill(page)
    assert caught.value.reason == reason and page.filled == []


@pytest.mark.parametrize(
    ("snippet", "expected"),
    [
        (_RC, True),
        ('<iframe src="https://newassets.hcaptcha.com/captcha/v1/frame"></iframe>', True),
        ('<div id="cf-challenge">Checking your browser</div>', True),
        ('<div class="captcha-challenge"><img src="grid.png"></div>', True),
        ("<p>We never show a captcha on this page.</p>", False),
        ('<iframe src="https://www.youtube.com/embed/abc"></iframe>', False),
    ],
)
@_sync
async def test_challenge_detection_uses_dom_signals_only(snippet: str, expected: bool) -> None:
    page = HtmlPage([_form(*_KNOWN, extra=snippet)])
    assert detect_challenge(await page.snapshot()) is expected
    assert detect_challenge(PageSnapshot()) is False


_QUERY = "ar=1&k=SITEKEY&co=ORIGIN&hl=en&v=VERSION"
_INVISIBLE_ENTERPRISE = f"https://www.recaptcha.net/recaptcha/enterprise/anchor?{_QUERY}&size=invisible&cb=CB"
_INVISIBLE_API2 = f"https://www.google.com/recaptcha/api2/anchor?{_QUERY}&size=invisible&cb=CB"
_CHECKBOX = f"https://www.google.com/recaptcha/api2/anchor?{_QUERY}&size=normal&cb=CB"
_BFRAME = "https://www.recaptcha.net/recaptcha/enterprise/bframe?hl=en&v=VERSION&k=SITEKEY"
_BADGE = ("grecaptcha-badge", "grecaptcha-logo")


@pytest.mark.parametrize(
    ("frames", "markers", "expected"),
    [
        ((_INVISIBLE_ENTERPRISE,), _BADGE, False),  # the live Greenhouse page before any interaction
        ((_INVISIBLE_API2,), _BADGE, False),
        ((_INVISIBLE_ENTERPRISE, _BFRAME), _BADGE, True),  # the invisible widget escalated to a visible challenge
        ((_CHECKBOX,), (), True),  # the "I'm not a robot" checkbox needs a human
        ((_INVISIBLE_ENTERPRISE,), ("g-recaptcha",), True),  # an explicit challenge container still counts
        (("https://newassets.hcaptcha.com/captcha/v1/frame?size=invisible",), (), True),  # other hosts unchanged
    ],
)
def test_invisible_recaptcha_anchor_alone_is_not_a_challenge(
    frames: tuple[str, ...], markers: tuple[str, ...], expected: bool
) -> None:
    assert detect_challenge(PageSnapshot(frames=frames, markers=markers)) is expected
