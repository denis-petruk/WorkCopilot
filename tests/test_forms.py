"""Offline Stage 04 tests: fill and route, CAPTCHA pause, account access and the submission gate on synthetic pages."""

from __future__ import annotations

import asyncio
import functools
import json
from pathlib import Path
from typing import Any, Literal

import pytest

from job_automation.benchmarks.forms import CASES_ROOT, HtmlPage, Recorded, main, make_pair, run_benchmark, summarize
from job_automation.benchmarks.tailor import build_candidate, build_job
from job_automation.candidate.models import Candidate
from job_automation.forms.account import AccountService, MailNotAuthorized, Purpose
from job_automation.forms.page import PageSnapshot, detect_challenge
from job_automation.forms.service import FormService
from job_automation.forms.submit import SubmissionGate
from job_automation.infrastructure.llm.form_answers import LLMFormAnswerer
from job_automation.infrastructure.storage.form_repo import FileFormRepository
from job_automation.jobs.models import Job
from job_automation.shared.llm_counting import CountingLLMPort

_DATA: dict[str, Any] = json.loads((CASES_ROOT / "tuning" / "cases-v1.json").read_text(encoding="utf-8"))
_RC = '<iframe src="https://www.google.com/recaptcha/api2/anchor"></iframe>'


def _sync(test: Any) -> Any:
    @functools.wraps(test)
    def wrapper(*args: Any, **kwargs: Any) -> None:
        asyncio.run(test(*args, **kwargs))

    return wrapper


def _field(i: str, label: str, *, req: bool = True, value: str = "", bad: bool = False, typ: str = "text") -> str:
    attrs = (
        (" required" if req else "") + (f' value="{value}"' if value else "") + (' aria-invalid="true"' if bad else "")
    )
    return f'<label for="{i}">{label}</label><input id="{i}" type="{typ}"{attrs}>'


def _form(*parts: str, final: bool = False, auth: bool = False, extra: str = "") -> str:
    return f"{extra}<form{' data-final' if final else ''}{' data-auth' if auth else ''}>{''.join(parts)}</form>"


_KNOWN = (_field("fn", "First name"), _field("em", "Email"), _field("ph", "Phone"))


class _Keys:
    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    def get(self, ref: str) -> str | None:
        return self.store.get(ref)

    def set(self, ref: str, secret: str) -> None:
        self.store[ref] = secret


class _Mail:
    def __init__(self, *, authorized: bool = True) -> None:
        self.asked: list[tuple[str, str]] = []
        self.authorized, self.codes = authorized, {"verification": "482913", "recovery": "reset-77"}

    async def message(self, site: str, purpose: Purpose) -> str | None:
        self.asked.append((site, purpose))
        if not self.authorized:
            raise MailNotAuthorized
        return self.codes[purpose]


class _Rig:
    def __init__(
        self, tmp_path: Path, responses: list[dict[str, Any]] | None = None, *, review: str = "submit"
    ) -> None:
        self.candidate: Candidate = build_candidate(_DATA["candidate"])
        self.job: Job = build_job(
            "job-0", {"title": "Engineer", "company": "Example Corp", "description": "x", "terms": ["Python"]}
        )
        self.repo = FileFormRepository(tmp_path / "data")
        self.gate = SubmissionGate(self.repo)
        self.llm = CountingLLMPort(Recorded(responses or []), record_requests=True)
        self.pauses: list[str] = []
        self.answers: list[bool] = [True]
        self.reviews: list[str] = [review]
        self.keys, self.mail = _Keys(), _Mail()
        self.account = AccountService(accounts=self.repo, keys=self.keys, mail=self.mail, pause=self._pause)
        self.service = FormService(
            port=LLMFormAnswerer(self.llm), candidate=lambda: self.candidate, repository=self.repo,
            gate=self.gate, pause=self._pause, review=self._review, account=self.account,
        )  # fmt: skip

    async def _pause(self, reason: str) -> bool:
        self.pauses.append(reason)
        return self.answers.pop(0) if self.answers else False

    async def _review(self, rows: Any) -> Literal["submit", "changes"]:
        return self.reviews.pop(0) if self.reviews else "submit"  # type: ignore[return-value]

    def prompts(self) -> str:
        return "\n".join(m.content for r in self.llm.recorded_requests for m in r.messages)


@pytest.fixture
def rig(tmp_path: Path) -> _Rig:
    return _Rig(tmp_path)


async def _values(page: HtmlPage) -> dict[str, str]:
    return {f.id: f.value for f in (await page.snapshot()).fields}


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
async def test_required_error_skips_reports_every_error_and_enqueues_nothing(rig: _Rig) -> None:
    """S04-01, S04-08"""
    page = HtmlPage(
        [
            _form(
                _field("ph", "Phone", bad=True), _field("em", "Email", bad=True), _field("ss", "Social security number")
            )
        ]
    )
    result = await rig.service.apply(rig.job, make_pair("job-0"), page, "r.docx")
    assert result.status == "skipped" and result.reasons == ("ERROR:Phone", "ERROR:Email")
    assert rig.repo.parked("job-0") is None and page.advanced == 0


@_sync
async def test_page_with_all_required_fields_valid_continues_to_the_next_page(rig: _Rig) -> None:
    """S04-01"""
    page = HtmlPage([_form(*_KNOWN), _form(*_KNOWN, final=True)])
    result = await rig.service.apply(rig.job, make_pair("job-0"), page, "r.docx")
    assert page.advanced == 1 and result.status == "applied"


@_sync
async def test_legal_answers_use_confirmed_scoped_facts_and_private_data_never_reaches_the_model(
    tmp_path: Path,
) -> None:
    """S04-09"""
    rig = _Rig(tmp_path, [{"answers": [{"id": "why", "value": "Backend work."}]}])
    yn = '<option value="Yes">Yes</option><option value="No">No</option>'
    page = HtmlPage(
        [
            _form(
                *_KNOWN,
                _field("dob", "Date of birth"),
                _field("ssn", "Social security number"),
                f'<label for="ca">Are you legally authorized to work in Canada?</label>'
                f'<select id="ca" required>{yn}</select>',
                f'<label for="us">Are you legally authorized to work in the United States?</label>'
                f'<select id="us" required>{yn}</select>',
                '<label for="why">Why us?</label><textarea id="why" required></textarea>',
            )
        ]
    )
    route = await rig.service.fill_page(rig.job, page)
    values = await _values(page)
    assert values["ca"] == "Yes" and values["dob"] == "1990-02-03"
    assert values["us"] in ("", "Yes") and route.reasons == (
        "MISSING:Social security number",
        "MISSING:Are you legally authorized to work in the United States?",
    )  # noqa: E501
    sent = rig.prompts()
    assert rig.llm.dispatched_calls == 1
    for private in ("mina@example.test", "555-0100", "1990-02-03", "Social security", "authorized to work"):
        assert private not in sent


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
    result = await rig.service.apply(rig.job, make_pair("job-0"), page, "r.docx")
    assert rig.pauses == ["CAPTCHA", "CAPTCHA"] and result.status == "applied"
    assert page.filled and set(page.filled) <= {"fn", "em", "ph"} and page.clicks == 1


@_sync
async def test_captcha_timeout_parks_the_posting_with_its_resume_step(rig: _Rig) -> None:
    """S04-12"""
    rig.answers = [False]
    page = HtmlPage([_form(*_KNOWN, extra=_RC)])
    result = await rig.service.apply(rig.job, make_pair("job-0"), page, "r.docx")
    assert result.status == "parked" and result.reasons == ("CAPTCHA_TIMEOUT",)
    saved = rig.repo.parked("job-0")
    assert saved is not None and saved["step"] == 0 and saved["documents"] == {"resume": 1, "letter": 1}
    assert page.filled == [] and page.clicks == 0


_AUTH_PAGES = [_form(_field("em", "Email"), auth=True), _form(*_KNOWN, final=True)]


@_sync
async def test_new_account_keeps_the_password_in_the_keychain_only(rig: _Rig) -> None:
    """S04-02, S04-05"""
    page = HtmlPage(_AUTH_PAGES, auth_results={"register": ["verify"]})
    result = await rig.service.apply(rig.job, make_pair("job-0"), page, "r.docx")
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
    result = await rig.service.apply(rig.job, make_pair("job-0"), page, "r.docx")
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
    result = await rig.service.apply(rig.job, make_pair("job-0"), page, "r.docx")
    assert rig.pauses == ["MAIL_AUTHORIZATION"] and result.status == "applied"
    assert {site for site, _ in rig.mail.asked} == {"www.indeed.com"}


@_sync
async def test_sign_in_mfa_skips_this_run_only(rig: _Rig) -> None:
    """S04-02, S04-05"""
    rig.repo.save_account("www.indeed.com", "mina@example.test", "ref-1")
    rig.keys.set("ref-1", "secret")
    page = HtmlPage(_AUTH_PAGES, auth_results={"login": ["mfa"]})
    result = await rig.service.apply(rig.job, make_pair("job-0"), page, "r.docx")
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
    result = await rig.service.apply(rig.job, make_pair("job-0"), page, "r.docx")
    assert result.status == "applied" and seen == ["dispatched"] and rig.repo.attempt("job-0") == "applied"
    again = await rig.service.apply(rig.job, make_pair("job-0"), HtmlPage([_form(*_KNOWN, final=True)]), "r.docx")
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
    result = await rig.service.apply(rig.job, make_pair("job-0"), page, "r.docx")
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
    result = await rig.service.apply(rig.job, make_pair("job-0"), page, "r.docx")
    assert result.status == "parked" and page.clicks == 0 and rig.gate.dispatch("job-0") is False


@_sync
async def test_automatic_mode_submits_without_review_and_unconfirmed_is_not_counted(rig: _Rig) -> None:
    """S04-10, S04-11"""
    rig.gate.set_review(False)
    page = HtmlPage([_form(*_KNOWN, final=True)], confirms=False)
    result = await rig.service.apply(rig.job, make_pair("job-0"), page, "r.docx")
    assert result.status == "unconfirmed" and rig.gate.applied("job-0") is False and rig.reviews == ["submit"]
    assert rig.gate.dispatch("job-0") is False  # never replayed


def test_benchmark_meets_the_stage_thresholds_offline(capsys: pytest.CaptureFixture[str]) -> None:
    """S04-13"""
    held = summarize(run_benchmark("held-out"))
    assert held["route_accuracy"] == 1.0 and held["field_accuracy"] == 1.0
    assert held["captcha_recall"] == 1.0 and held["captcha_precision"] >= 0.95 and held["resume_correct"] == 1.0
    assert main([]) == 0 and "PASS" in capsys.readouterr().out


def test_apply_page_prefers_apply_key_url_else_alias() -> None:
    """S07-01: the form opens the employer apply URL from the apply key, else the board alias."""
    from job_automation.jobs.models import JobFingerprint, JobLocation  # noqa: PLC0415
    from job_automation.jobs.policies import apply_key  # noqa: PLC0415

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


_WHY = '<label for="why">Why us?</label><textarea id="why" required></textarea>'
_REFUSAL = "The posting asks for a clearance level the facts do not state."


@_sync
async def test_resolver_error_skips_with_label_and_reason(tmp_path: Path) -> None:
    """S07-04: a required field the resolver refuses skips the posting with its label and reason."""
    rig = _Rig(tmp_path, [{"answers": [{"id": "why", "error": _REFUSAL}]}])
    page = HtmlPage([_form(*_KNOWN, _WHY, final=True)])
    result = await rig.service.apply(rig.job, make_pair("job-0"), page, "r.docx")
    assert result.status == "skipped" and result.reasons == (f"ERROR:Why us?:{_REFUSAL}",)
    assert rig.repo.parked("job-0") is None and rig.llm.dispatched_calls == 1


@_sync
async def test_answerer_maps_error_field(tmp_path: Path) -> None:
    """S07-04: the answerer returns a value, or ERROR:<reason> when the model refuses the field."""
    from job_automation.forms.service import AskField, FormRequest  # noqa: PLC0415

    answerer = LLMFormAnswerer(Recorded([{"answers": [{"id": "a", "value": "Yes"}, {"id": "b", "error": "no fact"}]}]))
    request = FormRequest(
        job_id="job-0", title="Engineer", company="Example Corp", evidence="",
        fields=tuple(AskField(id=i, label=i, kind="text", options=()) for i in ("a", "b")),
    )  # fmt: skip
    assert await answerer.answer(request) == {"a": "Yes", "b": "ERROR:no fact"}
