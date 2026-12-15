"""Unit tests for visible-only auth classification, non-legal model targets, and tool/port contracts."""

from __future__ import annotations

import json

import pytest

from job_automation.benchmarks.forms import CASES_ROOT
from job_automation.benchmarks.tailor import build_candidate
from job_automation.candidate.domain.models import Candidate
from job_automation.forms.domain.fill import is_non_legal_model_target
from job_automation.forms.domain.page import (
    AuthControl,
    AuthControlKind,
    AuthStepKind,
    FormField,
    PageSnapshot,
    classify_auth_page,
)
from job_automation.forms.domain.validate import validate_answers
from job_automation.forms.ports import (
    FormOpenWriterPort,
    FormToolLoopOutcome,
    FormToolLoopPort,
    FormToolLoopRequest,
    FormToolToolboxPort,
    OpenResponseRequest,
    PageError,
    PagePort,
    Purpose,
)
from job_automation.shared.llm import (
    LLMChatMessage,
    LLMToolPort,
    LLMToolRequest,
    LLMToolResponse,
    ToolCallItem,
    ToolSpec,
)
from job_automation.shared.llm_counting import CountingLLMPort
from tests.support.forms_rig import _Mail
from tests.support.offline import ScriptedLLM

_CANDIDATE_DATA = json.loads((CASES_ROOT / "tuning" / "cases-v1.json").read_text(encoding="utf-8"))["candidate"]


def _candidate() -> Candidate:
    return build_candidate(_CANDIDATE_DATA)


def _ctrl(cid: str, kind: AuthControlKind, label: str, *, visible: bool = True) -> AuthControl:
    return AuthControl(id=cid, kind=kind, label=label, visible=visible)


def test_visible_only_snapshot_ignores_hidden_password_and_keeps_file_upload() -> None:  # S36-01
    controls = (_ctrl("hidden_pw", "password", "Password", visible=False),)
    auth_step = classify_auth_page(controls, ("Apply for Engineer",))
    hidden_text = FormField(id="trap", label="Hidden text", kind="text", visible=False)
    visible_name = FormField(id="fn", label="First name", kind="text", required=True, visible=True)
    required_file = FormField(id="resume", label="Resume", kind="file", required=True, visible=False)
    snapshot = PageSnapshot(
        fields=(visible_name, required_file),
        auth=False,
        auth_step=auth_step,
        auth_controls=controls,
        has_next_button=True,
    )
    assert snapshot.auth is False
    assert snapshot.auth_step == "none"
    assert snapshot.has_next_button is True
    assert any(f.kind == "file" and f.required for f in snapshot.fields)
    profile = _candidate()
    assert not is_non_legal_model_target(hidden_text, profile)
    assert not is_non_legal_model_target(required_file, profile)


@pytest.mark.parametrize(
    ("controls", "cues", "expected_step"),
    [
        (
            (
                _ctrl("em", "email", "Email"),
                _ctrl("pw", "password", "Password", visible=False),
                _ctrl("si", "submit_sign_in", "Sign in"),
                _ctrl("cr", "switch_register", "Create account"),
            ),
            ("Sign in or create an account",),
            "email_first",
        ),
        (
            (
                _ctrl("em", "email", "Email"),
                _ctrl("cont", "submit_continue", "Continue"),
            ),
            ("Enter your email to continue",),
            "email_first",
        ),
        (
            (
                _ctrl("em", "email", "Email"),
                _ctrl("pw", "password", "Password"),
                _ctrl("si", "submit_sign_in", "Sign in"),
                _ctrl("sw", "switch_register", "Create account"),
                _ctrl("sso", "sso", "Sign in with Google"),
            ),
            ("Sign in", "Don't have an account? Create account"),
            "sign_in",
        ),
        (
            (
                _ctrl("em", "email", "Email"),
                _ctrl("pw", "password", "Password"),
                _ctrl("reg", "submit_register", "Create account"),
                _ctrl("sw", "switch_sign_in", "Sign in"),
            ),
            ("Create account", "Already have an account? Sign in"),
            "register",
        ),
        (
            (
                _ctrl("pw", "password", "Password"),
                _ctrl("cont", "submit_continue", "Continue"),
            ),
            ("Create your account", "Confirm password"),
            "register",
        ),
        (
            (
                _ctrl("otp", "code", "Verification code"),
                _ctrl("sub", "submit_code", "Verify"),
            ),
            ("Enter the 6-digit verification code sent to your email",),
            "code_entry",
        ),
        (
            (
                _ctrl("otp", "code", "Security code"),
                _ctrl("sub", "submit_code", "Verify"),
            ),
            ("Enter the 6-digit code from your authenticator app (2FA)",),
            "secondary_mfa",
        ),
        (
            (
                _ctrl("otp", "code", "Code"),
                _ctrl("sub", "submit_code", "Submit"),
            ),
            ("We sent an SMS text message verification code to your phone",),
            "secondary_mfa",
        ),
        (
            (_ctrl("g", "sso", "Sign in with Google"),),
            ("Continue with SSO",),
            "sso_only",
        ),
        (
            (),
            ("Sign in with Google or Okta single sign-on",),
            "sso_only",
        ),
        (
            (),
            ("Postal code", "Work experience"),
            "none",
        ),
    ],
)
def test_classify_auth_page_covers_all_auth_step_kinds(
    controls: tuple[AuthControl, ...],
    cues: tuple[str, ...],
    expected_step: AuthStepKind,
) -> None:  # S36-01, S36-03
    assert classify_auth_page(controls, cues) == expected_step


def test_is_non_legal_model_target_rejects_protected_and_resolved_fields() -> None:  # S36-04
    profile = _candidate()

    assert not is_non_legal_model_target(
        FormField(id="wa", label="Are you legally authorized to work in Canada?", kind="radio", options=("Yes", "No")),
        profile,
    )
    assert not is_non_legal_model_target(
        FormField(id="sp", label="Will you require visa sponsorship?", kind="select", options=("Yes", "No")),
        profile,
    )
    assert not is_non_legal_model_target(
        FormField(id="cn", label="I agree to the privacy policy", kind="checkbox"),
        profile,
    )
    assert not is_non_legal_model_target(
        FormField(id="dob", label="Date of birth", kind="text"),
        profile,
    )
    assert not is_non_legal_model_target(
        FormField(id="ssn", label="Social Security Number", kind="text"),
        profile,
    )
    assert not is_non_legal_model_target(
        FormField(id="fn_empty", label="First name", kind="text", value=""),
        profile,
    )
    assert not is_non_legal_model_target(
        FormField(id="why_filled", label="Why do you want to work here?", kind="textarea", value="Already answered"),
        profile,
    )
    assert not is_non_legal_model_target(
        FormField(id="hidden_q", label="Years of Python experience", kind="text", visible=False),
        profile,
    )

    assert is_non_legal_model_target(
        FormField(id="why", label="Why do you want to work at Example Corp?", kind="textarea", required=True),
        profile,
    )
    assert is_non_legal_model_target(
        FormField(id="exp", label="Years of Python experience", kind="text"),
        profile,
    )
    assert is_non_legal_model_target(
        FormField(id="mode", label="Preferred work arrangement", kind="radio", options=("Remote", "Hybrid")),
        profile,
    )
    assert is_non_legal_model_target(
        FormField(
            id="src",
            label="How did you hear about this role?",
            kind="select",
            options=("Job board", "Referral"),
        ),
        profile,
    )


def test_validate_answers_matches_and_drops_radio_options() -> None:  # S36-04
    fields = [
        FormField(id="r1", label="Preferred work arrangement", kind="radio", options=("Remote only", "Hybrid")),
        FormField(id="r2", label="Notice flexibility", kind="radio", options=("Immediate", "Two weeks")),
    ]
    result = validate_answers(fields, {"r1": "remote", "r2": "Next year"}, {})
    assert result.accepted == {"r1": "Remote only"}
    assert result.dropped == ("r2",)


def test_tool_port_contracts_and_counting_llm_tool_recording() -> None:  # S36-01, S36-04
    tool = ToolSpec(
        name="fill_form_fields",
        description="Fill form fields",
        parameters_schema={"type": "object", "properties": {"answers": {"type": "object"}}},
    )
    request = LLMToolRequest(
        prompt_id="forms.tool_loop",
        prompt_version="1",
        messages=(LLMChatMessage(role="user", content="Inspect page"),),
        tools=(tool,),
    )
    canned = LLMToolResponse(
        content="",
        tool_calls=(ToolCallItem(id="call-1", name="fill_form_fields", arguments={"answers": {"q1": "Remote"}}),),
        input_tokens=10,
        output_tokens=5,
    )
    scripted = ScriptedLLM(tool_script={"forms.tool_loop": [canned]})
    counting = CountingLLMPort(scripted, record_requests=True)
    assert isinstance(counting, LLMToolPort)
    response = counting.invoke_tools(request)
    assert response == canned
    assert counting.dispatched_calls == 1
    assert request in counting.recorded_requests

    loop_req = FormToolLoopRequest(site="boards.example.test", posting_title="Engineer", company="Example Corp")
    loop_out = FormToolLoopOutcome(status="completed", llm_calls_used=1, filled_non_legal_ids=("q1",))
    open_req = OpenResponseRequest(
        posting_title="Engineer",
        company="Example Corp",
        resume_context_redacted="Python backend experience",
        questions=(FormField(id="why", label="Why this role?", kind="textarea"),),
    )
    assert loop_req.max_llm_calls == 8
    assert loop_out.filled_non_legal_ids == ("q1",)
    assert open_req.questions[0].id == "why"
    assert PageError("hidden_input", "fill", "pw").code == "hidden_input"
    purpose: Purpose = "login_code"
    assert purpose in _Mail().codes
    assert all(
        proto is not None
        for proto in (PagePort, FormToolToolboxPort, FormOpenWriterPort, FormToolLoopPort)
    )
