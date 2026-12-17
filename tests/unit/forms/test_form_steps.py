"""S31-03: the FormService step API (fill / submit with a cursor) that the run graph drives; `apply` stays a facade."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal, cast

import pytest

from job_automation.forms.application.service import FillStep, FormCursor, FormService, SubmitStep
from job_automation.forms.domain.page import AuthControl, AuthStepKind, FormField, PageSnapshot
from job_automation.forms.ports import (
    FormOpenWriterPort,
    FormToolLoopOutcome,
    FormToolLoopPort,
    FormToolLoopRequest,
    FormToolToolboxPort,
    OpenResponseRequest,
    PageError,
    PagePort,
)
from job_automation.infrastructure.llm.form_answers import LLMFormAnswerer
from job_automation.jobs.domain.models import Job, JobFingerprint, JobLocation
from job_automation.shared.llm import LLMChatMessage, LLMError, LLMToolRequest, LLMToolResponse, ToolCallItem
from job_automation.shared.llm_counting import CountingLLMPort
from tests.support.forms_rig import _KNOWN, _field, _form, _Rig, _sync
from tests.support.html_page import HtmlPage
from tests.support.offline import ScriptedLLM
from tests.support.sample_data import make_pair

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


@dataclass
class _AuthAndFormPage:
    snapshots: list[PageSnapshot]
    index: int = 0
    values: dict[str, str] = field(default_factory=dict)
    clicked_auth: list[str] = field(default_factory=list)
    filled_auth: list[tuple[str, str]] = field(default_factory=list)
    hidden_password_fills: int = 0
    submitted_clicks: int = 0
    advanced: int = 0

    def _snap(self) -> PageSnapshot:
        return self.snapshots[min(self.index, len(self.snapshots) - 1)]

    async def snapshot(self) -> PageSnapshot:
        snap = self._snap()
        if not self.values:
            return snap
        fields = tuple(f.model_copy(update={"value": self.values.get(f.id, f.value)}) for f in snap.fields)
        return snap.model_copy(update={"fields": fields})

    async def fill(self, field_id: str, value: str) -> None:
        self.values[field_id] = value

    async def upload(self, field_id: str, path: str) -> None:
        self.values[field_id] = path

    async def advance(self) -> None:
        self.advanced += 1
        self.index += 1
        self.values.clear()

    async def submit(self) -> None:
        self.submitted_clicks += 1

    async def submitted(self) -> bool:
        return True

    async def captcha_status(self) -> Literal["success", "unclear"]:
        return "success"

    async def auth(
        self, step: Literal["login", "register", "reset_request", "reset"], email: str, secret: str = "", code: str = ""
    ) -> Literal["ok", "transient", "rejected", "verify", "mfa"]:
        return "ok"

    async def enter_code(self, code: str) -> bool:
        self.index += 1
        return True

    async def click_auth(self, control_id: str) -> None:
        self.clicked_auth.append(control_id)
        if control_id in ("si", "reg", "ver"):
            self.index += 1

    async def fill_auth_control(self, control_id: str, value: str) -> None:
        for ctrl in self._snap().auth_controls:
            if ctrl.id == control_id and ctrl.kind == "password" and not ctrl.visible:
                self.hidden_password_fills += 1
                raise PageError("hidden_input", "login", control_id)
        self.filled_auth.append((control_id, value))

    async def wait_settle(self, timeout_ms: int = 4000) -> None:
        return None


class _ScriptedLoop(FormToolLoopPort):
    def __init__(
        self, script: Callable[[FormToolLoopRequest, FormToolToolboxPort], Awaitable[FormToolLoopOutcome]]
    ) -> None:
        self._script = script
        self.calls = 0

    async def run(self, request: FormToolLoopRequest, toolbox: FormToolToolboxPort) -> FormToolLoopOutcome:
        self.calls += 1
        return await self._script(request, toolbox)


class _FakeWriter(FormOpenWriterPort):
    def __init__(self, answers: dict[str, str]) -> None:
        self.answers = answers
        self.requests: list[OpenResponseRequest] = []

    def draft(self, request: OpenResponseRequest) -> dict[str, str]:
        self.requests.append(request)
        return dict(self.answers)


def _known_snapshot(*, final: bool = True, extra: tuple[FormField, ...] = ()) -> PageSnapshot:
    return PageSnapshot(
        fields=(
            FormField(id="fn", label="First name", kind="text", required=True),
            FormField(id="em", label="Email", kind="text", required=True),
            FormField(id="ph", label="Phone", kind="text", required=True),
            *extra,
        ),
        final=final,
    )


def _job_for_site(rig: _Rig, url: str) -> Job:
    key = url.removeprefix("https://")
    return rig.job.model_copy(
        update={"fingerprint": JobFingerprint(company=key, title="apply-key", location=JobLocation(city="apply-key"))}
    )


@_sync
async def test_two_step_email_then_password_signin_with_keychain_credential(rig: _Rig) -> None:  # S36-01, D9
    job = _job_for_site(rig, "https://jobs.example.test/apply?id=1")
    secret = "KeychainSecret!77"
    rig.keys.set("job-automation:jobs.example.test", secret)
    email_first = PageSnapshot(
        auth=True,
        auth_step="email_first",
        auth_controls=(
            AuthControl(id="em", kind="email", label="Email", visible=True),
            AuthControl(id="pw", kind="password", label="Password", visible=False),
            AuthControl(id="si", kind="submit_sign_in", label="Sign in", visible=True),
            AuthControl(id="cr", kind="switch_register", label="Create account", visible=True),
        ),
    )
    sign_in = PageSnapshot(
        auth=True,
        auth_step="sign_in",
        auth_controls=(
            AuthControl(id="em", kind="email", label="Email", visible=True),
            AuthControl(id="pw", kind="password", label="Password", visible=True),
            AuthControl(id="si", kind="submit_sign_in", label="Sign in", visible=True),
        ),
    )

    async def script(_: FormToolLoopRequest, box: FormToolToolboxPort) -> FormToolLoopOutcome:
        page0 = await box.inspect_page()
        assert page0["auth_step"] == "email_first"
        cred = await box.check_site_credential()
        assert cred["exists"] is True
        await box.fill_auth_credentials(str(cred["handle"]), "si")
        page1 = await box.inspect_page()
        assert page1["auth_step"] == "sign_in"
        await box.fill_auth_credentials(str(cred["handle"]), "si")
        return FormToolLoopOutcome(status="completed", llm_calls_used=2)

    loop = _ScriptedLoop(script)
    service = FormService(
        port=LLMFormAnswerer(rig.llm),
        candidate=lambda: rig.candidate,
        repository=rig.repo,
        gate=rig.gate,
        pause=rig._pause,
        review=rig._review,
        account=rig.account,
        trace=lambda name, data: rig.trace.append((name, dict(data))),
        tool_loop=loop,
    )
    page = _AuthAndFormPage([email_first, sign_in, _known_snapshot(final=True)])
    step = await service.fill(cast(PagePort, page), job, make_pair("job-0"), None, resume_path="r.docx")
    assert step.status == "review"
    assert loop.calls == 1
    assert page.hidden_password_fills == 0
    assert "cr" not in page.clicked_auth
    assert ("pw", secret) in page.filled_auth
    assert all(secret not in str(row) for row in rig.trace)
    assert any("auth_step" in data for _, data in rig.trace)


@_sync
async def test_missing_credential_registers_stores_keychain_only_and_hides_password(rig: _Rig) -> None:  # S36-02
    job = _job_for_site(rig, "https://jobs.example.test/apply?id=2")
    rig.gate.set_review(False)
    counting_tools = CountingLLMPort(
        ScriptedLLM(
            tool_script={
                "forms.tool_loop": [
                    LLMToolResponse(
                        content="",
                        tool_calls=(ToolCallItem(id="1", name="create_account_credential", arguments={}),),
                    )
                ]
            }
        ),
        record_requests=True,
    )
    register = PageSnapshot(
        auth=True,
        auth_step="register",
        auth_controls=(
            AuthControl(id="em", kind="email", label="Email", visible=True),
            AuthControl(id="pw", kind="password", label="Password", visible=True),
            AuthControl(id="reg", kind="submit_register", label="Create account", visible=True),
        ),
    )
    code_page = PageSnapshot(
        auth=True,
        auth_step="code_entry",
        auth_controls=(
            AuthControl(id="otp", kind="code", label="Verification code", visible=True),
            AuthControl(id="ver", kind="submit_code", label="Verify", visible=True),
        ),
    )

    async def script(_: FormToolLoopRequest, box: FormToolToolboxPort) -> FormToolLoopOutcome:
        counting_tools.invoke_tools(
            LLMToolRequest(
                prompt_id="forms.tool_loop",
                prompt_version="1",
                messages=(LLMChatMessage(role="user", content="Register account"),),
                tools=(),
            )
        )
        assert (await box.check_site_credential())["exists"] is False
        created = await box.create_account_credential()
        await box.fill_auth_credentials(str(created["handle"]), "reg")
        otp = await box.fetch_email_verification_code("verification")
        await box.apply_email_verification_code(str(otp["otp_handle"]), "ver")
        return FormToolLoopOutcome(status="completed", llm_calls_used=1)

    service = FormService(
        port=LLMFormAnswerer(rig.llm),
        candidate=lambda: rig.candidate,
        repository=rig.repo,
        gate=rig.gate,
        pause=rig._pause,
        review=rig._review,
        account=rig.account,
        trace=lambda name, data: rig.trace.append((name, dict(data))),
        tool_loop=_ScriptedLoop(script),
    )
    page = _AuthAndFormPage([register, code_page, _known_snapshot(final=True)])
    res = await service.apply(job, make_pair("job-0"), cast(PagePort, page), "r.docx")
    assert res.status == "applied"
    secret = rig.keys.get("job-automation:jobs.example.test")
    assert secret is not None and len(secret) >= 16
    expected_account = (rig.candidate.personal_info.email, "job-automation:jobs.example.test")
    assert rig.repo.account("jobs.example.test") == expected_account
    assert all(secret not in str(req) for req in counting_tools.recorded_requests)
    assert all(secret not in str(row) and "482913" not in str(row) for row in rig.trace)


async def _unused_loop(_: FormToolLoopRequest, __: FormToolToolboxPort) -> FormToolLoopOutcome:
    raise AssertionError("tool loop should not run")


@pytest.mark.parametrize("step", ["secondary_mfa", "sso_only"])
@_sync
async def test_secondary_mfa_and_sso_only_park_fail_closed(rig: _Rig, step: AuthStepKind) -> None:  # S36-03
    job = _job_for_site(rig, "https://jobs.example.test/apply?id=3")
    controls = (
        (AuthControl(id="otp", kind="code", label="Authenticator code", visible=True),)
        if step == "secondary_mfa"
        else (AuthControl(id="sso", kind="sso", label="Sign in with Google", visible=True),)
    )
    loop = _ScriptedLoop(_unused_loop)
    service = FormService(
        port=LLMFormAnswerer(rig.llm),
        candidate=lambda: rig.candidate,
        repository=rig.repo,
        gate=rig.gate,
        pause=rig._pause,
        review=rig._review,
        account=rig.account,
        trace=lambda name, data: rig.trace.append((name, dict(data))),
        tool_loop=loop,
    )
    page = _AuthAndFormPage([PageSnapshot(auth=True, auth_step=step, auth_controls=controls)])
    out = await service.fill(cast(PagePort, page), job, make_pair("job-0"), None, resume_path="r.docx")
    assert out.status == "skipped"
    assert out.reasons == ("MFA",) if step == "secondary_mfa" else out.reasons == ("SSO_ONLY",)
    assert loop.calls == 0 and rig.mail.asked == [] and rig.llm.dispatched_calls == 0


@_sync
async def test_legal_and_hard_pii_never_overridden_and_zero_submit_tools_exposed(rig: _Rig) -> None:  # S36-04
    job = _job_for_site(rig, "https://jobs.example.test/apply?id=4")
    writer = _FakeWriter({"why": "Excited about the systems engineering work."})
    clean_loop = _ScriptedLoop(_unused_loop)
    service = FormService(
        port=LLMFormAnswerer(rig.llm),
        candidate=lambda: rig.candidate,
        repository=rig.repo,
        gate=rig.gate,
        pause=rig._pause,
        review=rig._review,
        account=rig.account,
        trace=lambda name, data: rig.trace.append((name, dict(data))),
        tool_loop=clean_loop,
        open_writer=writer,
    )
    # Clean deterministic page uses 0 LLM / tool-loop calls
    clean_page = _AuthAndFormPage([_known_snapshot(final=True)])
    clean_step = await service.fill(cast(PagePort, clean_page), job, make_pair("job-0"), None, resume_path="r.docx")
    assert clean_step.status == "review" and clean_loop.calls == 0 and rig.llm.dispatched_calls == 0

    # Mixed page: legal + hard_pii + open textarea -> protected fields never overridden, missing hard_pii parks
    async def mixed_script(_: FormToolLoopRequest, box: FormToolToolboxPort) -> FormToolLoopOutcome:
        inspected = await box.inspect_page()
        fields_list = cast(list[dict[str, Any]], inspected["fields"])
        ids = {f["id"] for f in fields_list}
        assert "ssn" not in ids and "dob" not in ids
        res = await box.fill_form_fields({"wa": "No", "ssn": "000-00-0000"})
        refused = cast(dict[str, str], res["refused"])
        assert set(refused) >= {"wa", "ssn"}
        await box.draft_open_response(["why"])
        return FormToolLoopOutcome(status="completed", llm_calls_used=1, protected_refusals=2, open_drafted=1)

    service_mixed = FormService(
        port=LLMFormAnswerer(rig.llm),
        candidate=lambda: rig.candidate,
        repository=rig.repo,
        gate=rig.gate,
        pause=rig._pause,
        review=rig._review,
        account=rig.account,
        trace=lambda name, data: rig.trace.append((name, dict(data))),
        tool_loop=_ScriptedLoop(mixed_script),
        open_writer=writer,
    )
    mixed_page = _AuthAndFormPage(
        [
            _known_snapshot(
                final=True,
                extra=(
                    FormField(
                        id="wa",
                        label="Are you legally authorized to work in Canada?",
                        kind="radio",
                        required=True,
                        options=("Yes", "No"),
                    ),
                    FormField(id="dob", label="Date of birth", kind="text", required=True),
                    FormField(id="ssn", label="Social security number", kind="text", required=True),
                    FormField(id="why", label="Why do you want to work here?", kind="textarea", required=True),
                ),
            )
        ]
    )
    parked_step = await service_mixed.fill(
        cast(PagePort, mixed_page),
        job,
        make_pair("job-0"),
        None,
        resume_path="r.docx",
        resume_context="Built APIs. SSN 123-45-6789.",
    )
    assert parked_step.status == "parked" and "MISSING:Social security number" in parked_step.reasons
    assert mixed_page.values["wa"] == "Yes"
    assert mixed_page.values["why"] == "Excited about the systems engineering work."
    assert "123-45-6789" not in writer.requests[0].resume_context_redacted
    assert any(d.get("protected_refusals") == "2" and d.get("open_drafted") == "1" for _, d in rig.trace)

    # Vault is always cleared in finally even when tool_loop raises PageError
    seen_vaults: list[Any] = []

    async def failing_script(_: FormToolLoopRequest, box: FormToolToolboxPort) -> FormToolLoopOutcome:
        cred = await box.create_account_credential()
        assert cred["handle"]
        seen_vaults.append((box, str(cred["handle"])))
        raise PageError("browser_error", "fill", "why")

    failing_service = FormService(
        port=LLMFormAnswerer(rig.llm),
        candidate=lambda: rig.candidate,
        repository=rig.repo,
        gate=rig.gate,
        pause=rig._pause,
        review=rig._review,
        account=rig.account,
        tool_loop=_ScriptedLoop(failing_script),
    )
    err_page = _AuthAndFormPage(
        [_known_snapshot(final=True, extra=(FormField(id="why", label="Why?", kind="textarea"),))]
    )
    with pytest.raises(PageError):
        await failing_service.fill(
            cast(PagePort, err_page),
            job,
            make_pair("job-0"),
            None,
            resume_path="r.docx",
        )
    box_used, handle_used = seen_vaults[0]
    assert box_used._vault.get(handle_used) is None


def _auth_form_form_snapshots() -> list[PageSnapshot]:
    sign_in = PageSnapshot(
        auth=True,
        auth_step="sign_in",
        auth_controls=(
            AuthControl(id="em", kind="email", label="Email", visible=True),
            AuthControl(id="pw", kind="password", label="Password", visible=True),
            AuthControl(id="si", kind="submit_sign_in", label="Sign in", visible=True),
        ),
    )
    extra = (FormField(id="why", label="Why?", kind="textarea"),)
    return [sign_in, _known_snapshot(final=False, extra=extra), _known_snapshot(final=True, extra=extra)]


def _service(rig: _Rig, loop: FormToolLoopPort) -> FormService:
    return FormService(
        port=LLMFormAnswerer(rig.llm),
        candidate=lambda: rig.candidate,
        repository=rig.repo,
        gate=rig.gate,
        pause=rig._pause,
        review=rig._review,
        account=rig.account,
        tool_loop=loop,
    )


@_sync
async def test_posting_wide_budget_caps_auth_and_form_pages_at_ten_calls(rig: _Rig) -> None:  # G4, S36-04, F1
    job = _job_for_site(rig, "https://jobs.example.test/apply?id=2")
    rig.keys.set("job-automation:jobs.example.test", "KeychainSecret!77")
    spent: list[int] = []

    async def greedy(req: FormToolLoopRequest, box: FormToolToolboxPort) -> FormToolLoopOutcome:
        if req.max_llm_calls <= 0:
            return FormToolLoopOutcome(status="budget_exhausted", reason_code="budget_exhausted")
        spent.append(req.max_llm_calls)
        snap = await box.inspect_page()
        if snap["auth"]:
            await box.click_auth_control("si")
        else:
            await box.advance_form_page()
        return FormToolLoopOutcome(status="completed", llm_calls_used=req.max_llm_calls)

    page = _AuthAndFormPage(_auth_form_form_snapshots())
    step = await _service(rig, _ScriptedLoop(greedy)).fill(
        cast(PagePort, page), job, make_pair("job-0"), None, resume_path="r.docx"
    )
    assert sum(spent) <= 10
    assert step.status == "parked" and step.reasons == ("TOOL_BUDGET_EXHAUSTED",)


@_sync
async def test_llm_error_during_auth_parks_instead_of_stopping_the_run(rig: _Rig) -> None:  # G4, F3
    job = _job_for_site(rig, "https://jobs.example.test/apply?id=3")
    rig.keys.set("job-automation:jobs.example.test", "KeychainSecret!77")

    async def failing(_: FormToolLoopRequest, __: FormToolToolboxPort) -> FormToolLoopOutcome:
        raise LLMError("ollama down")

    page = _AuthAndFormPage(_auth_form_form_snapshots())
    step = await _service(rig, _ScriptedLoop(failing)).fill(
        cast(PagePort, page), job, make_pair("job-0"), None, resume_path="r.docx"
    )
    assert step.status == "parked" and step.reasons == ("LLM_ERROR",)
