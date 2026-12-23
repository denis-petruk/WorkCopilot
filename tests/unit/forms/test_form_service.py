"""Filling page by page, uploads, CAPTCHA, sign-in and stuck pages, on synthetic pages."""

from __future__ import annotations

from pathlib import Path

import pytest

from job_automation.forms.application.service import CAPTCHA, LATER_PAGES, FormUnusable
from job_automation.forms.domain.page import FormField, PageSnapshot, detect_challenge
from job_automation.jobs.domain.models import JobFingerprint, JobLocation
from job_automation.jobs.domain.policies import apply_key
from tests.support.forms_rig import _KNOWN, _field, _form, _Rig, _sync, _values
from tests.support.html_page import HtmlPage
from tests.support.sample_data import build_job

_RC = '<iframe src="https://www.google.com/recaptcha/api2/anchor"></iframe>'


@pytest.fixture
def rig(tmp_path: Path) -> _Rig:
    return _Rig(tmp_path)


@_sync
async def test_known_values_fill_every_page_up_to_the_last_with_no_model_call(rig: _Rig) -> None:
    page = HtmlPage([_form(*_KNOWN), _form(*_KNOWN, _field("nt", "Notice period (days)"), final=True)])
    assert await rig.fill(page) == () and page.advanced == 1 and rig.writer.requests == []
    assert await _values(page) == {"fn": "Mina", "em": "mina@example.test", "ph": "555-0100", "nt": "0"}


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


@pytest.mark.parametrize("final", [True, False])
@_sync
async def test_a_captcha_on_a_form_goes_to_the_owner_with_the_page_filled(rig: _Rig, final: bool) -> None:
    page = HtmlPage([_form(*_KNOWN, final=final, extra=_RC), _form(*_KNOWN, final=True)])
    assert await rig.fill(page) == ((CAPTCHA,) if final else (CAPTCHA, LATER_PAGES))
    assert page.values["fn"] == "Mina" and page.advanced == 0


@pytest.mark.parametrize(("html", "reason"), [
    ('<div id="cf-challenge">Checking your browser</div>', "CAPTCHA_BLOCKED"),
    (_form(_field("em", "Email"), _field("pw", "Password", typ="password"), auth=True), "ACCOUNT_REQUIRED"),
])  # fmt: skip
@_sync
async def test_a_page_behind_a_check_or_a_sign_in_is_left_untouched(rig: _Rig, html: str, reason: str) -> None:
    page = HtmlPage([html])
    with pytest.raises(FormUnusable) as caught:
        await rig.fill(page)
    assert caught.value.reason == reason and page.filled == [] and page.advanced == 0


@_sync
async def test_a_form_that_does_not_move_on_is_given_up(rig: _Rig) -> None:
    class Stuck(HtmlPage):
        async def advance(self) -> None:
            self.advanced += 1

    page = Stuck([_form(_field("x", "Optional", req=False))])
    with pytest.raises(FormUnusable) as caught:
        await rig.fill(page)
    assert caught.value.reason == "FORM_STUCK" and page.advanced == 2


@_sync
async def test_a_form_without_an_end_is_given_up(rig: _Rig) -> None:
    pages = [_form(_field(f"x{n}", "Optional", req=False)) for n in range(20)]
    with pytest.raises(FormUnusable) as caught:
        await rig.fill(HtmlPage(pages))
    assert caught.value.reason == "PAGE_LIMIT"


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


def test_apply_page_prefers_apply_key_url_else_alias() -> None:
    """S07-01: the form opens the employer apply URL from the apply key, else the board alias."""
    job = build_job("job-1", {"title": "Engineer", "company": "Example Corp", "description": "x", "terms": ["Python"]})
    key = apply_key("https://Careers.Example.com/jobs/7?gh_jid=7&utm_source=indeed", "Example Corp", None)
    assert key is not None
    applying = job.model_copy(
        update={"fingerprint": JobFingerprint(company=key, title="apply-key", location=JobLocation(city="apply-key"))}
    )
    requisition = job.model_copy(
        update={"fingerprint": JobFingerprint(company="example corp#r-1", title="apply-key",
                                              location=JobLocation(city="apply-key"))}
    )  # fmt: skip
    assert applying.apply_page == "https://careers.example.com/jobs/7?gh_jid=7"
    assert requisition.apply_page == job.apply_page == job.aliases[0].url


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
