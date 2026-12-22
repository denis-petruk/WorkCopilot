"""Fill and route, CAPTCHA pause, account access, stuck pages and the submission gate, on synthetic pages."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from job_automation.forms.domain.page import FormField, PageSnapshot, detect_challenge
from job_automation.forms.ports import (
    AskField,
    FormRequest,
    FormToolLoopOutcome,
    FormToolLoopRequest,
    FormToolToolboxPort,
)
from job_automation.infrastructure.llm.form_answers import LLMFormAnswerer
from job_automation.infrastructure.storage.form_repo import FileFormRepository
from job_automation.jobs.domain.models import JobFingerprint, JobLocation
from job_automation.jobs.domain.policies import apply_key
from tests.support.forms_rig import _KNOWN, _field, _form, _Rig, _select, _sync, _values
from tests.support.html_page import HtmlPage
from tests.support.sample_data import Recorded, build_job, make_pair

_RC = '<iframe src="https://www.google.com/recaptcha/api2/anchor"></iframe>'


@pytest.fixture
def rig(tmp_path: Path) -> _Rig:
    return _Rig(tmp_path)


@_sync
async def test_known_values_fill_and_read_back_with_zero_calls_and_notice_defaults_to_zero(rig: _Rig) -> None:
    """S04-07"""
    page = HtmlPage([_form(*_KNOWN, _field("nt", "Notice period (days)"))])
    route = await rig.service.fill_page(rig.job, page)
    assert route.route == "continue" and rig.llm.dispatched_calls == 0
    assert await _values(page) == {"fn": "Mina", "em": "mina@example.test", "ph": "555-0100", "nt": "0"}


@_sync
async def test_upload_autofill_conflict_is_corrected_and_the_actual_value_read_back(rig: _Rig) -> None:
    """S04-07"""
    page = HtmlPage(
        [_form(_field("rs", "Resume", typ="file"), *_KNOWN, final=True)], autofill={"em": "stale@example.test"}
    )
    result = await rig.service.apply(rig.job, make_pair("job-0"), page, "/tmp/resume.docx")
    assert result.status == "applied"
    assert (await _values(page))["em"] == "mina@example.test" and (await _values(page))["rs"] == "resume.docx"
    assert rig.llm.dispatched_calls == 0


@_sync
async def test_resume_is_not_uploaded_to_a_cover_letter_field(rig: _Rig) -> None:
    page = HtmlPage([_form(_field("letter", "Cover letter", typ="file", req=False), *_KNOWN, final=True)])
    step = await rig.fill(page)
    assert not step.cursor.uploaded and (await _values(page))["letter"] == "" and page.clicks == 0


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
    assert paused.status == "captcha" and paused.cursor.page_index == 0 and page.advanced == page.clicks == 0
    page.shown = False
    ready = await rig.fill(page, cursor=paused.cursor)
    assert ready.status == "review" and ready.cursor.page_index == 0 and page.advanced == page.clicks == 0


@_sync
async def test_unresolved_eligible_fields_go_in_one_call_and_invalid_choices_are_discarded(tmp_path: Path) -> None:
    """S04-07"""
    rig = _Rig(tmp_path, [{"answers": [{"id": "why", "value": "I enjoy backend work."}, {"id": "yo", "value": "10"}]}])
    why = '<label for="why">Why us?</label><textarea id="why" required></textarea>'
    options = '<option value="0-2">0-2</option><option value="3-5">3-5</option>'
    yo = f'<label for="yo">Years</label><select id="yo" required>{options}</select>'
    page = HtmlPage([_form(*_KNOWN, why, yo)])
    route = await rig.service.fill_page(rig.job, page)
    assert rig.llm.dispatched_calls == 1
    assert (await _values(page))["why"] == "I enjoy backend work." and (await _values(page))["yo"] != "10"
    assert route.route == "park" and route.reasons == ("MISSING:Years",)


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
    route = await rig.service.fill_page(rig.job, page)
    assert route.route == "park"
    assert route.reasons == ("MISSING:Social security number", "MISSING:Passport number")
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
    result = await rig.apply(page)
    assert result.status == "parked" and result.reasons == ("MISSING:Social security number",)
    assert page.advanced == 0 and page.clicks == 0


@_sync
async def test_page_with_all_required_fields_valid_continues_to_the_next_page(rig: _Rig) -> None:
    """S04-01"""
    page = HtmlPage([_form(*_KNOWN), _form(*_KNOWN, final=True)])
    result = await rig.apply(page)
    assert page.advanced == 1 and result.status == "applied"


@_sync
async def test_legal_answers_use_confirmed_scoped_facts_and_private_data_never_reaches_the_model(
    tmp_path: Path,
) -> None:
    """S04-09"""
    rig = _Rig(tmp_path, [{"answers": [{"id": "why", "value": "Backend work."}]}])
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
    route = await rig.service.fill_page(rig.job, page)
    values = await _values(page)
    assert values["ca"] == "Yes" and values["dob"] == "1990-02-03"
    assert values["us"] == ""  # no confirmed entry for this country: the user answers, never "No"
    assert route.reasons == (  # stage-34 D7
        "MISSING:Social security number", "MISSING:Are you legally authorized to work in the United States?",
    )
    sent = rig.prompts()
    assert rig.llm.dispatched_calls == 1
    for private in ("mina@example.test", "555-0100", "1990-02-03", "Social security"):
        assert private not in sent
    # stage-34 D17: legal labels are context only (resolved, no options, never answerable by the model)
    assert "Canada? | resolved required\n" in sent and "United States? | resolved required\n" in sent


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
async def test_captcha_freezes_the_run_and_resumes_the_same_posting_only_on_confirmed_success(rig: _Rig) -> None:
    """S04-06, S04-12"""
    rig.answers = [True, True]
    page = HtmlPage([_form(*_KNOWN, extra=_RC), _form(*_KNOWN, final=True)], progress=["unclear", "success"])
    result = await rig.apply(page)
    assert rig.pauses == ["CAPTCHA", "CAPTCHA"] and result.status == "applied"
    assert page.filled and set(page.filled) <= {"fn", "em", "ph"} and page.clicks == 1


@_sync
async def test_captcha_timeout_parks_the_posting_with_its_resume_step(rig: _Rig) -> None:
    """S04-12"""
    rig.answers = [False]
    page = HtmlPage([_form(*_KNOWN, extra=_RC)])
    result = await rig.apply(page)
    assert result.status == "parked" and result.reasons == ("CAPTCHA_TIMEOUT",)
    saved = rig.repo.parked("job-0")
    assert saved is not None and saved["step"] == 0 and saved["documents"] == {"resume": 1, "letter": 1}
    assert page.filled == [] and page.clicks == 0


_AUTH_PAGES = [_form(_field("em", "Email"), auth=True), _form(*_KNOWN, final=True)]


@_sync
async def test_new_account_keeps_the_password_in_the_keychain_only(rig: _Rig) -> None:
    """S04-02, S04-05"""
    page = HtmlPage(_AUTH_PAGES, auth_results={"register": ["verify"]})
    result = await rig.apply(page)
    assert result.status == "applied" and page.codes == ["482913"]
    secret = page.auth_calls[0][2]
    ref = rig.repo.account("example.test") or rig.repo.account("www.indeed.com")
    assert ref is not None and rig.keys.store[ref[1]] == secret
    stored = "".join(p.read_text() for p in (rig.repo._root / "accounts").iterdir())  # noqa: SLF001
    assert secret not in stored and "482913" not in stored and secret not in rig.prompts()


@_sync
async def test_transient_error_retries_once_then_rejected_credentials_recover_and_replace_the_password(
    rig: _Rig,
) -> None:
    """S04-05"""
    rig.repo.save_account("www.indeed.com", "mina@example.test", "ref-1")
    rig.keys.set("ref-1", "old-secret")
    page = HtmlPage(_AUTH_PAGES, auth_results={"login": ["transient", "rejected", "ok"]})
    result = await rig.apply(page)
    steps = [c[0] for c in page.auth_calls]
    assert steps == ["login", "login", "reset_request", "reset", "login"] and result.status == "applied"
    assert rig.keys.store["ref-1"] != "old-secret" and rig.keys.store["ref-1"] == page.auth_calls[3][2]


@_sync
async def test_first_mailbox_authorization_pauses_then_resumes_the_same_step_for_the_current_site_only(
    rig: _Rig,
) -> None:
    """S04-02"""
    rig.repo.save_account("www.indeed.com", "mina@example.test", "ref-1")
    rig.keys.set("ref-1", "old-secret")
    rig.mail.authorized = False

    async def authorize(reason: str) -> bool:
        rig.pauses.append(reason)
        rig.mail.authorized = True
        return True

    rig.account.pause = authorize
    page = HtmlPage(_AUTH_PAGES, auth_results={"login": ["rejected"]})
    result = await rig.apply(page)
    assert rig.pauses == ["MAIL_AUTHORIZATION"] and result.status == "applied"
    assert {site for site, _ in rig.mail.asked} == {"www.indeed.com"}


@_sync
async def test_sign_in_mfa_skips_this_run_only(rig: _Rig) -> None:
    """S04-02, S04-05"""
    rig.repo.save_account("www.indeed.com", "mina@example.test", "ref-1")
    rig.keys.set("ref-1", "secret")
    page = HtmlPage(_AUTH_PAGES, auth_results={"login": ["mfa"]})
    result = await rig.apply(page)
    assert (result.status, result.reasons) == ("skipped", ("MFA",)) and rig.repo.parked("job-0") is None
    assert rig.mail.asked == []


@_sync
async def test_final_review_defaults_on_and_yes_submit_authorizes_one_click_after_persisting_the_attempt(
    rig: _Rig,
) -> None:
    """S04-10, S04-11"""
    seen: list[str | None] = []
    page = HtmlPage([_form(*_KNOWN, final=True)], on_submit=lambda: seen.append(rig.repo.attempt("job-0")))
    assert rig.gate.reviewing() is True
    result = await rig.apply(page)
    assert result.status == "applied" and seen == ["dispatched"] and rig.repo.attempt("job-0") == "applied"
    again = await rig.apply(HtmlPage([_form(*_KNOWN, final=True)]))
    assert again.status == "blocked" and page.clicks == 1


@_sync
async def test_change_request_returns_to_filling_and_review_runs_again(tmp_path: Path) -> None:
    """S04-10"""
    rig = _Rig(tmp_path, review="changes")
    rig.reviews = ["changes", "submit"]
    shown: list[int] = []
    original = rig._review

    async def review(rows: Any) -> Any:
        shown.append(len(rows))
        return await original(rows)

    rig.service.review = review
    page = HtmlPage([_form(*_KNOWN, final=True)])
    result = await rig.apply(page)
    assert shown == [3, 3] and result.status == "applied" and page.clicks == 1


@_sync
async def test_automatic_authorization_persists_shows_a_notice_and_is_revoked_before_dispatch(rig: _Rig) -> None:
    """S04-10"""
    assert rig.gate.notice() is None and rig.gate.set_review(False) != ""
    assert FileFormRepository(rig.repo._root).final_review() is False and rig.gate.notice()  # noqa: SLF001
    assert rig.repo.document_review() is True
    page = HtmlPage([_form(*_KNOWN, final=True)])
    rig.gate.set_review(True)
    rig.reviews = ["changes"] * 5
    result = await rig.apply(page)
    assert result.status == "parked" and page.clicks == 0 and rig.gate.dispatch("job-0") is False


@_sync
async def test_automatic_mode_submits_without_review_and_unconfirmed_is_not_counted(rig: _Rig) -> None:
    """S04-10, S04-11"""
    rig.gate.set_review(False)
    page = HtmlPage([_form(*_KNOWN, final=True)], confirms=False)
    result = await rig.apply(page)
    assert result.status == "unconfirmed" and rig.gate.applied("job-0") is False and rig.reviews == ["submit"]
    assert rig.gate.dispatch("job-0") is False  # never replayed



_WHY = '<label for="why">Why us?</label><textarea id="why" required></textarea>'


_REFUSAL = "The posting asks for a clearance level the facts do not state."


@_sync
async def test_a_field_the_resolver_refuses_is_left_to_the_owner(tmp_path: Path) -> None:
    """S07-04: a required field the resolver refuses is named for the owner, and nothing is clicked."""
    rig = _Rig(tmp_path, [{"answers": [{"id": "why", "error": _REFUSAL}]}])
    page = HtmlPage([_form(*_KNOWN, _WHY, final=True)])
    result = await rig.apply(page)
    assert result.status == "parked" and result.reasons == ("ERROR:Why us?",)
    assert page.clicks == 0 and rig.llm.dispatched_calls == 1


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


@_sync
async def test_answerer_maps_error_field() -> None:
    """S07-04: the answerer returns a value, or ERROR:<reason> when the model refuses the field."""
    answerer = LLMFormAnswerer(Recorded([{"answers": [{"id": "a", "value": "Yes"}, {"id": "b", "error": "no fact"}]}]))
    request = FormRequest(
        job_id="job-0", title="Engineer", company="Example Corp", evidence="",
        fields=tuple(AskField(id=i, label=i, kind="text", options=()) for i in ("a", "b")),
    )  # fmt: skip
    assert await answerer.answer(request) == {"a": "Yes", "b": "ERROR:no fact"}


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
    await rig.service.fill_page(rig.job, HtmlPage([_form(_field("x", "Secret label", req=False))]))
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
