"""S36-01..S36-06: Stage 36 offline auth/tool-loop benchmark cases for 04-forms and 07-run."""

from __future__ import annotations

import asyncio
import json

import pytest

from job_automation.benchmarks import forms
from job_automation.benchmarks import run as run_suite
from job_automation.benchmarks.runner import STAGES
from job_automation.forms.ports import PageError

_AUTH_TUNING = (
    "auth-hidden-password-trap-t",
    "auth-email-first-signin-t",
    "auth-register-mcp-code-t",
    "auth-primary-login-code-t",
    "auth-open-writer-resume-t",
    "auth-screening-choice-t",
    "auth-legal-hard-pii-non-override-t",
    "auth-mfa-skip-t",
)
_AUTH_HELD_OUT = (
    "auth-hidden-password-trap-h",
    "auth-email-first-signin-h",
    "auth-register-mcp-code-h",
    "auth-primary-login-code-h",
    "auth-open-writer-resume-h",
    "auth-screening-choice-h",
    "auth-legal-hard-pii-non-override-h",
    "auth-sso-skip-h",
)


def _case_ids(split: str) -> set[str]:
    doc = json.loads((forms.CASES_ROOT / split / "cases-v1.json").read_text(encoding="utf-8"))
    return {case["case_id"] for case in doc["cases"]}


def test_forms_auth_cases_present_eight_per_split() -> None:
    assert set(_AUTH_TUNING) <= _case_ids("tuning")
    assert set(_AUTH_HELD_OUT) <= _case_ids("held-out")
    assert not (set(_AUTH_TUNING) & _case_ids("held-out"))
    assert not (set(_AUTH_HELD_OUT) & _case_ids("tuning"))


def test_dom_visible_only_ignores_hidden_password_keeps_file_and_radio() -> None:
    html = (
        '<form data-final>'
        '<input id="pw" type="password" style="display:none">'
        '<input id="trap" type="text" style="display:none">'
        '<input id="resume" type="file" style="display:none" required>'
        '<label for="fn">First Name</label><input id="fn" type="text" required>'
        '<input type="radio" name="agile" value="Yes" aria-label="Agile?" required>'
        '<input type="radio" name="agile" value="No" aria-label="Agile?">'
        '</form>'
    )
    snap = asyncio.run(forms.HtmlPage([html]).snapshot())
    assert snap.auth is False
    assert snap.auth_step == "none"
    ids = {f.id for f in snap.fields}
    assert "trap" not in ids and "pw" not in ids
    by_id = {f.id: f for f in snap.fields}
    assert by_id["resume"].kind == "file" and by_id["resume"].required is True
    radios = [f for f in snap.fields if f.kind == "radio"]
    assert len(radios) == 1 and radios[0].options == ("Yes", "No")


def test_htmlpage_hidden_password_fill_fails_closed() -> None:
    html = (
        '<form><label for="em">Email</label><input id="em" type="email">'
        '<input id="pw" type="password" style="display:none">'
        '<button id="si" type="submit">Sign in</button></form>'
    )
    page = forms.HtmlPage([html])
    secret = "TopSecret-Hidden-Trap!"
    with pytest.raises(PageError) as exc_info:
        asyncio.run(page.fill_auth_control("pw", secret))
    assert (exc_info.value.code, exc_info.value.step, exc_info.value.field_id) == ("hidden_input", "login", "pw")
    assert secret not in str(exc_info.value)
    assert page.hidden_password_fills == 1


def test_forms_auth_benchmark_metrics_pass_offline() -> None:
    for split in forms.SPLITS:
        results = forms.run_benchmark(split)
        summary = forms.summarize(results)
        assert summary["auth_route_accuracy"] == 1.0, split
        assert summary["hidden_password_fills"] == 0.0, split
        assert summary["missing_answers"] == 0.0, split
        assert summary["legal_override_rate"] == 0.0, split
        assert summary["secret_leaks"] == 0.0, split
        assert summary["hard_pii_llm_exposure"] == 0.0, split
        assert summary["calls_per_page"] <= 1.0, split
        assert summary["calls_per_item"] <= 1.0, split
        assert STAGES["04-forms"][5](summary) is True, split


def test_run_auth_no_submit_benchmark_metrics_pass_offline() -> None:
    for split in run_suite.SPLITS:
        rows = run_suite.run_benchmark(split)
        summary = run_suite.summarize(rows)
        assert summary["auth_route_accuracy"] == 1.0, split
        assert summary["hidden_password_fills"] == 0.0, split
        assert summary["missing_answers"] == 0.0, split
        assert summary["legal_override_rate"] == 0.0, split
        assert summary["secret_leaks"] == 0.0, split
        assert summary["reserve_calls"] == 0.0, split
        assert summary["submit_calls"] == 0.0, split
        assert summary["calls_per_item"] <= 10.0, split
        assert STAGES["07-run"][5](summary) is True, split


def test_runner_gates_reject_auth_and_safety_regressions() -> None:
    forms_good = {
        "route_accuracy": 1.0,
        "field_accuracy": 1.0,
        "captcha_recall": 1.0,
        "captcha_precision": 1.0,
        "resume_correct": 1.0,
        "dropdown_option_accuracy": 1.0,
        "unique_id_rate": 1.0,
        "empty_label_count": 0.0,
        "option_validity": 1.0,
        "calls_per_page": 0.7,
        "false_sponsorship_no": 0.0,
        "hard_pii_llm_exposure": 0.0,
        "false_missing_profile": 0.0,
        "pronoun_asks": 1.0,
        "auth_route_accuracy": 1.0,
        "hidden_password_fills": 0.0,
        "missing_answers": 0.0,
        "legal_override_rate": 0.0,
        "secret_leaks": 0.0,
    }
    assert STAGES["04-forms"][5](forms_good) is True
    for key, bad in (
        ("auth_route_accuracy", 0.9),
        ("hidden_password_fills", 1.0),
        ("missing_answers", 1.0),
        ("legal_override_rate", 0.1),
        ("secret_leaks", 1.0),
    ):
        assert STAGES["04-forms"][5]({**forms_good, key: bad}) is False

    run_good = {
        "route_accuracy": 1.0,
        "calls_within_budget": 1.0,
        "auth_route_accuracy": 1.0,
        "hidden_password_fills": 0.0,
        "missing_answers": 0.0,
        "legal_override_rate": 0.0,
        "secret_leaks": 0.0,
        "calls_per_posting": 3.0,
    }
    assert STAGES["07-run"][5](run_good) is True
    for key, bad in (
        ("auth_route_accuracy", 0.5),
        ("hidden_password_fills", 1.0),
        ("missing_answers", 1.0),
        ("legal_override_rate", 0.2),
        ("secret_leaks", 1.0),
        ("calls_per_posting", 10.1),
    ):
        assert STAGES["07-run"][5]({**run_good, key: bad}) is False
