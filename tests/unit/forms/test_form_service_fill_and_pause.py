"""Fill and route, CAPTCHA pause, sign-in pages and stuck pages, on synthetic pages."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from job_automation.forms.domain.page import FormField, PageSnapshot, detect_challenge
from job_automation.forms.ports import FormToolLoopOutcome, FormToolLoopRequest, FormToolToolboxPort
from job_automation.jobs.domain.models import JobFingerprint, JobLocation
from job_automation.jobs.domain.policies import apply_key
from tests.support.forms_rig import _KNOWN, _field, _form, _Rig, _select, _sync, _values
from tests.support.html_page import HtmlPage
from tests.support.sample_data import build_job

_RC = '<iframe src="https://www.google.com/recaptcha/api2/anchor"></iframe>'


@pytest.fixture
def rig(tmp_path: Path) -> _Rig:
    return _Rig(tmp_path)


@_sync
async def test_known_values_fill_and_read_back_with_zero_calls_and_notice_defaults_to_zero(rig: _Rig) -> None:
    """S04-07"""
    page = HtmlPage([_form(*_KNOWN, _field("nt", "Notice period (days)"), final=True)])
    step = await rig.fill(page)
    assert step.status == "review" and rig.llm.dispatched_calls == 0
    assert await _values(page) == {"fn": "Mina", "em": "mina@example.test", "ph": "555-0100", "nt": "0"}


@_sync
async def test_upload_autofill_conflict_is_corrected_and_the_actual_value_read_back(rig: _Rig) -> None:
    """S04-07"""
    page = HtmlPage(
        [_form(_field("rs", "Resume", typ="file"), *_KNOWN, final=True)], autofill={"em": "stale@example.test"}
    )
    step = await rig.fill(page)
    assert step.status == "review"
    assert (await _values(page))["em"] == "mina@example.test" and (await _values(page))["rs"] == "resume.pdf"
    assert rig.llm.dispatched_calls == 0


@_sync
async def test_resume_is_not_uploaded_to_a_cover_letter_field(rig: _Rig) -> None:
    page = HtmlPage([_form(_field("letter", "Cover letter", typ="file", req=False), *_KNOWN, final=True)])
    step = await rig.fill(page)
    assert not step.cursor.uploaded and (await _values(page))["letter"] == ""


@_sync
async def test_challenge_appearing_during_fill_returns_pause_without_advancing(rig: _Rig) -> None:
    class LateChallenge(HtmlPage):
        shown: bool = False

        async def fill(self, field_id: str, value: str) -> None:
            await super().fill(field_id, value)
            self.shown = True

        async def snapshot(self) -> PageSnapshot:
            snapshot = await super().snapshot()
            return snapshot.model_copy(update={"markers": ("captcha-challenge",)}) if self.shown else snapshot

    page = LateChallenge([_form(*_KNOWN, final=True)])
    paused = await rig.fill(page)
    assert paused.status == "captcha" and paused.cursor.page_index == 0 and page.advanced == 0
    page.shown = False
    ready = await rig.fill(page, cursor=paused.cursor)
    assert ready.status == "review" and ready.cursor.page_index == 0 and page.advanced == 0


@_sync
async def test_an_open_question_is_drafted_and_an_invalid_choice_is_left_to_the_owner(tmp_path: Path) -> None:
    """S04-07"""
    rig = _Rig(tmp_path, answers={"why": "I enjoy backend work.", "yo": "10"})
    why = '<label for="why">Why us?</label><textarea id="why" required></textarea>'
    options = '<option value="0-2">0-2</option><option value="3-5">3-5</option>'
    yo = f'<label for="yo">Years</label><select id="yo" required>{options}</select>'
    page = HtmlPage([_form(*_KNOWN, why, yo)])
    step = await rig.fill(page)
    assert (await _values(page))["why"] == "I enjoy backend work." and (await _values(page))["yo"] != "10"
    assert step.status == "parked" and step.reasons == ("MISSING:Years",)


@_sync
async def test_two_missing_required_facts_park_with_both_labels_and_optional_stays_blank(rig: _Rig) -> None:
    """S04-08"""
    page = HtmlPage(
        [
            _form(
                _field("ss", "Social security number"),
                _field("pp", "Passport number"),
                _field("mn", "Middle name", req=False),
                *_KNOWN,
            )
        ]
    )
    step = await rig.fill(page)
    assert step.status == "parked"
    assert step.reasons == ("MISSING:Social security number", "MISSING:Passport number")
    assert (await _values(page))["mn"] == "" and rig.llm.dispatched_calls == 0


@_sync
async def test_rejected_fields_are_the_owners_and_a_missing_identifier_still_parks(rig: _Rig) -> None:
    """S04-01, S04-08"""
    page = HtmlPage(
        [
            _form(
                _field("ph", "Phone", bad=True), _field("em", "Email", bad=True), _field("ss", "Social security number")
            )
        ]
    )
    result = await rig.fill(page)
    assert result.status == "parked" and result.reasons == ("MISSING:Social security number",)
    assert page.advanced == 0


@_sync
async def test_page_with_all_required_fields_valid_continues_to_the_next_page(rig: _Rig) -> None:
    """S04-01"""
    page = HtmlPage([_form(*_KNOWN), _form(*_KNOWN, final=True)])
    result = await rig.fill(page)
    assert page.advanced == 1 and result.status == "review"


@_sync
async def test_legal_answers_use_confirmed_scoped_facts_and_private_data_never_reaches_the_model(
    tmp_path: Path,
) -> None:
    """S04-09"""
    rig = _Rig(tmp_path, answers={"why": "Backend work."})
    page = HtmlPage(
        [
            _form(
                *_KNOWN,
                _field("dob", "Date of birth"),
                _field("ssn", "Social security number"),
                _select("ca", "Are you legally authorized to work in Canada?", ("Yes", "No")),
                _select("us", "Are you legally authorized to work in the United States?", ("Yes", "No")),
                '<label for="why">Why us?</label><textarea id="why" required></textarea>',
            )
        ]
    )
    step = await rig.fill(page)
    values = await _values(page)
    assert values["ca"] == "Yes" and values["dob"] == "1990-02-03"
    assert values["us"] == ""  # no confirmed entry for this country: the user answers, never "No"
    assert step.reasons == (  # stage-34 D7
        "MISSING:Social security number", "MISSING:Are you legally authorized to work in the United States?",
    )
    sent = rig.prompts()
    for private in ("mina@example.test", "555-0100", "1990-02-03", "Social security"):
        assert private not in sent
    # stage-34 D17: the model sees a legal question only as one it may not edit
    results = [m.content for m in rig.llm.recorded_tool_requests[-1].messages if m.role == "tool"]
    seen = json.loads(results[0].split("\n")[1])["fields"]
    editable = {f["id"]: f["editable"] for f in seen}
    assert editable["why"] and not editable["ca"] and not editable["us"]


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
async def test_challenge_detection_uses_dom_signals_only_with_zero_calls(
    rig: _Rig, snippet: str, expected: bool
) -> None:
    """S04-12"""
    page = HtmlPage([_form(*_KNOWN, extra=snippet)])
    assert detect_challenge(await page.snapshot()) is expected
    assert detect_challenge(PageSnapshot()) is False and rig.llm.dispatched_calls == 0


@_sync
async def test_a_captcha_stops_the_fill_and_the_same_posting_resumes_from_its_cursor(rig: _Rig) -> None:
    """S04-06, S04-12"""
    page = HtmlPage([_form(*_KNOWN, extra=_RC), _form(*_KNOWN, final=True)], progress=["success"])
    paused = await rig.fill(page)
    assert paused.status == "captcha" and page.filled == []
    assert await page.captcha_status() == "success"  # the owner passed the check in the browser
    ready = await rig.fill(page, cursor=paused.cursor)
    assert ready.status == "review" and set(page.filled) <= {"fn", "em", "ph"}


@_sync
async def test_a_sign_in_page_is_set_aside_untouched(rig: _Rig) -> None:
    """S04-02"""
    page = HtmlPage([_form(_field("em", "Email"), _field("pw", "Password", typ="password"), auth=True)])
    step = await rig.fill(page)
    assert (step.status, step.reasons) == ("skipped", ("ACCOUNT_REQUIRED",))
    assert page.filled == [] and page.advanced == 0
    assert rig.llm.dispatched_calls == 0 and rig.repo.parked("job-0") is None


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


class _Stuck(HtmlPage):
    def __init__(self, banner: bool = False) -> None:
        super().__init__([_form(_field("x", "Optional", req=False))])
        self.banner = banner
        self.advances = 0

    async def snapshot(self) -> PageSnapshot:
        return (await super().snapshot()).model_copy(update={"cookie_banner_survived": self.banner})

    async def advance(self) -> None:
        self.advances += 1


@pytest.mark.parametrize(("banner", "reason"), [(False, "stuck_no_progress"), (True, "cookie_blocked")])
@_sync
async def test_stuck_form_parks_within_two_pages(tmp_path: Path, banner: bool, reason: str) -> None:
    page = _Stuck(banner)
    result = await _Rig(tmp_path).fill(page)
    assert result.status == "parked" and result.reasons == (reason,)
    assert result.details and page.advances == 2


@pytest.mark.parametrize("changed", ["url", "fields", "step_signature"])
@_sync
async def test_progress_resets_stuck_counter(tmp_path: Path, changed: str) -> None:
    class Changing(_Stuck):
        async def snapshot(self) -> PageSnapshot:
            snap = await super().snapshot()
            if self.advances >= 2:
                value = {"url": "https://private.invalid", "step_signature": "secret heading",
                         "fields": (FormField(id="new", label="Private", required=False),)}[changed]
                return snap.model_copy(update={changed: value})
            return snap

    rig, page = _Rig(tmp_path), Changing()
    result = await rig.fill(page)
    assert result.status == "parked" and result.reasons == ("stuck_no_progress",)
    assert page.advances == 4
    assert "private.invalid" not in str(rig.trace) and "secret heading" not in str(rig.trace)


@_sync
async def test_the_page_trace_holds_counts_and_codes_never_a_label(tmp_path: Path) -> None:
    rig = _Rig(tmp_path)
    await rig.fill(HtmlPage([_form(_field("x", "Secret label", req=False), final=True)]))
    records = [data for name, data in rig.trace if name == "form_page_answers"]
    assert records and {"page", "fields_count", "action", "reason"} <= records[0].keys()
    assert "Secret label" not in str(records)


class _ParkingLoop:
    """A scripted tool loop: optionally fills fields, then parks with a model-written reason."""

    def __init__(self, fill: dict[str, str] | None = None) -> None:
        self.runs = 0
        self.fill = fill or {}

    async def run(self, request: FormToolLoopRequest, toolbox: FormToolToolboxPort) -> FormToolLoopOutcome:
        self.runs += 1
        if self.fill:
            await toolbox.fill_form_fields(self.fill)
        await toolbox.park_application("required_field_unfillable")
        return FormToolLoopOutcome(
            status="unresolvable_field", reason_code="required_field_unfillable", llm_calls_used=1
        )


@pytest.mark.parametrize(("extra", "fill", "runs", "parked"), [
    (_field("co", "Current Company", req=False), {}, 0, False),  # only optional fields empty: the loop is not run
    (_field("why", "Why this team?"), {"why": "I enjoy building reliable services."}, 1, False),  # park rechecked
    (_field("why", "Why this team?"), {}, 1, True),  # truly empty: parks and names the field
])  # fmt: skip
@_sync
async def test_a_model_park_is_rechecked_against_the_page(
    tmp_path: Path, extra: str, fill: dict[str, str], runs: int, parked: bool
) -> None:
    loop = _ParkingLoop(fill)
    rig = _Rig(tmp_path)
    rig.service.tool_loop = loop
    step = await rig.fill(HtmlPage([_form(*_KNOWN, extra, final=True)]))
    assert loop.runs == runs and (step.status == "parked") is parked
    assert ("MISSING:Why this team?" in step.reasons) is parked
    assert "required_field_unfillable" not in step.reasons
