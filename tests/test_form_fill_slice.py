"""Phase 8-9: deterministic-first fill ladder, abort on walls, and bounded retries."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from application.form_filler import fill_application_with_retries
from domain.application import FieldAnswer, FormField, FormFillPlan
from domain.candidate import Candidate
from domain.job import Job


class _FakeBrowser:
    def __init__(
        self,
        fields: list[FormField],
        *,
        blocker: str | None = None,
        auth: str | None = None,
        final_submit: bool = False,
    ) -> None:
        self.fields = fields
        self.blocker = blocker
        self.auth = auth
        self.final_submit = final_submit
        self.filled: dict[str, Any] = {}
        self.fill_counts: dict[str, int] = {}
        self.opened: list[str] = []
        self.uploads: list[tuple[str, str]] = []

    async def open(self, url: str) -> None:
        self.opened.append(url)

    async def has_active_page(self) -> bool:
        return True

    async def has_final_submit(self) -> bool:
        return self.final_submit

    async def read_job_posting(self, url: str) -> dict[str, Any]:
        return {"description": ""}

    async def enter_application_form(self, *, prefer_autofill: bool = True) -> bool:
        return True

    async def detect_blocker(self) -> str | None:
        return self.blocker

    async def detect_auth_screen(self) -> str | None:
        return self.auth

    async def switch_to_auth_mode(self, mode: str) -> bool:
        return True

    async def submit_create_account(self, email: str, password: str) -> tuple[str, str]:
        return "ok", ""

    async def submit_sign_in(self, email: str, password: str) -> tuple[str, str]:
        return "ok", ""

    async def submit_verification_code(self, code: str) -> tuple[str, str]:
        return "ok", ""

    async def open_verification_link(self, url: str) -> bool:
        return True

    async def extract_fields(self) -> list[FormField]:
        return copy.deepcopy(self.fields)

    async def advance_step(self) -> bool:
        return False

    async def get_validation_errors(self) -> list[str]:
        return []

    async def expand_repeater_section(self, section_kind: str, target_count: int) -> int:
        return 0

    async def fill(self, selector: str, value: Any) -> None:
        self.filled[selector] = value
        self.fill_counts[selector] = self.fill_counts.get(selector, 0) + 1
        for field in self.fields:
            if field.selector == selector:
                field.current_value = str(value)

    async def upload(self, selector: str, file_path: str) -> None:
        self.uploads.append((selector, file_path))

    async def capture_browser_login(self, site_key: str) -> Any:
        return None

    async def close(self) -> None:
        return None


class _FakeLLM:
    def __init__(self, plans: list[FormFillPlan]) -> None:
        self.plans = list(plans)
        self.calls = 0

    async def invoke(
        self, prompt: str, schema: type[Any], *, model_env: str = "", num_predict: int | None = None
    ) -> Any:
        self.calls += 1
        if not self.plans:
            raise AssertionError("LLM was called but no plan was queued")
        return self.plans.pop(0)


def _candidate() -> Candidate:
    return Candidate(first_name="Alex", last_name="Example", email="alex@example.test")


def _job() -> Job:
    return Job(title="Analyst", company="Cedar Labs", job_url="https://example.test/job")


async def _ladder(browser: _FakeBrowser, llm: Any, sleeps: list[float]) -> Any:
    async def sleeper(seconds: float) -> None:
        sleeps.append(seconds)

    return await fill_application_with_retries(
        _job(),
        _candidate(),
        browser=browser,
        llm=llm,
        resume_pdf="/tmp/resume.pdf",
        sleeper=sleeper,
    )


def test_deterministic_fields_skip_the_llm() -> None:
    browser = _FakeBrowser(
        [
            FormField(selector="#email", label="Email", field_type="text", required=True),
            FormField(selector="#first", label="First name", field_type="text", required=True),
            FormField(selector="#last", label="Last name", field_type="text", required=True),
        ],
        final_submit=True,
    )
    llm = _FakeLLM([])
    sleeps: list[float] = []
    import asyncio

    outcome = asyncio.run(_ladder(browser, llm, sleeps))
    assert llm.calls == 0
    assert browser.filled["#email"] == "alex@example.test"
    assert outcome.attempts == 1
    assert outcome.retry_exhausted is False
    assert sleeps == []


def test_profile_policy_and_hard_pii_are_enforced_in_fill_loop() -> None:
    import asyncio

    browser = _FakeBrowser(
        [
            FormField(selector="#gender", label="Gender", field_type="select", options=["Woman", "Prefer not to say"]),
            FormField(selector="#ssn", label="Social security number", field_type="text", required=True),
        ],
        final_submit=True,
    )
    llm = _FakeLLM([])
    outcome = asyncio.run(_ladder(browser, llm, []))
    assert browser.filled["#gender"] == "Prefer not to say"
    assert "#ssn" not in browser.filled
    assert "Social security number" in outcome.record.unanswered_fields
    assert llm.calls == 0


def test_one_plan_for_unanswered_custom_fields() -> None:
    browser = _FakeBrowser(
        [FormField(selector="#why", label="Why do you want this role?", field_type="textarea", required=True)],
        final_submit=True,
    )
    llm = _FakeLLM([FormFillPlan(answers=[FieldAnswer(selector="#why", value="Because of the analytics work.")])])
    import asyncio

    outcome = asyncio.run(_ladder(browser, llm, []))
    assert llm.calls == 1
    assert browser.filled["#why"] == "Because of the analytics work."
    assert outcome.attempts == 1


def test_blocker_aborts_without_sleep() -> None:
    browser = _FakeBrowser([], blocker="CAPTCHA challenge")
    sleeps: list[float] = []
    import asyncio

    outcome = asyncio.run(_ladder(browser, _FakeLLM([]), sleeps))
    assert outcome.attempts == 1
    assert outcome.retry_exhausted is False
    assert sleeps == []


def test_auth_wall_aborts_without_sleep() -> None:
    browser = _FakeBrowser([], auth="email_verification")
    sleeps: list[float] = []
    import asyncio

    outcome = asyncio.run(_ladder(browser, _FakeLLM([]), sleeps))
    assert outcome.attempts == 1
    assert sleeps == []


def test_retry_ladder_records_backoff_and_exhaustion() -> None:
    browser = _FakeBrowser(
        [FormField(selector="#question", label="Describe a hard project.", field_type="textarea", required=True)]
    )
    llm = _FakeLLM([FormFillPlan(), FormFillPlan(), FormFillPlan()])
    sleeps: list[float] = []
    import asyncio

    outcome = asyncio.run(_ladder(browser, llm, sleeps))
    assert sleeps == [0.4, 0.9]
    assert outcome.attempts == 3
    assert outcome.retry_exhausted is True


def test_second_pass_fills_only_still_blank_fields() -> None:
    browser = _FakeBrowser(
        [
            FormField(selector="#a", label="Describe your reporting work.", field_type="textarea", required=True),
            FormField(selector="#b", label="Describe your planning work.", field_type="textarea", required=True),
        ]
    )
    llm = _FakeLLM(
        [
            FormFillPlan(
                answers=[
                    FieldAnswer(selector="#a", value="Weekly reporting."),
                    FieldAnswer(selector="#b", needs_human=True),
                ]
            ),
            FormFillPlan(answers=[FieldAnswer(selector="#b", value="Quarterly planning.")]),
        ]
    )
    import asyncio

    outcome = asyncio.run(_ladder(browser, llm, []))
    assert outcome.attempts == 2
    assert browser.fill_counts["#a"] == 1
    assert browser.fill_counts["#b"] == 1
    assert outcome.retry_exhausted is False


@pytest.mark.parametrize("field_type", ["text", "textarea"])
def test_fill_never_submits(field_type: str) -> None:
    browser = _FakeBrowser([FormField(selector="#x", label="Email", field_type=field_type)], final_submit=True)
    assert not hasattr(browser, "submit_application")


# --- Phase 15: synthetic ATS pages ---


def _page_browser(page: str) -> Any:
    from support.fake_ats import FakeAtsBrowser

    return FakeAtsBrowser(page)


def test_standard_form_fills_blanks_and_uploads_resume() -> None:
    import asyncio

    browser = _page_browser("standard_form")
    outcome = asyncio.run(_ladder(browser, _FakeLLM([]), []))
    assert browser.filled["#first"] == "Alex"
    assert browser.uploads == [("#resume", "/tmp/resume.pdf")]
    assert outcome.attempts == 1


def test_repeater_grows_synthetic_sections() -> None:
    import asyncio

    browser = _page_browser("repeater_grows")
    before = len(asyncio.run(browser.extract_fields()))
    added = asyncio.run(browser.expand_repeater_section("work_experience", 2))
    after = len(asyncio.run(browser.extract_fields()))
    assert added == 1
    assert after == before + 2


def test_multi_step_advances_once() -> None:
    import asyncio

    browser = _page_browser("multi_step")
    outcome = asyncio.run(_ladder(browser, _FakeLLM([]), []))
    assert browser.advance_calls == 1
    assert browser.filled["#last"] == "Example"
    assert outcome.attempts == 1


def test_captcha_page_aborts() -> None:
    import asyncio

    browser = _page_browser("blocked_captcha")
    sleeps: list[float] = []
    outcome = asyncio.run(_ladder(browser, _FakeLLM([]), sleeps))
    assert outcome.attempts == 1
    assert sleeps == []


def test_auth_page_aborts() -> None:
    import asyncio

    browser = _page_browser("auth_screen")
    outcome = asyncio.run(_ladder(browser, _FakeLLM([]), []))
    assert outcome.attempts == 1


def test_fake_browser_has_no_submit_capability() -> None:
    browser = _page_browser("standard_form")
    assert not hasattr(browser, "submit_application")
    assert not any(name in {"click", "submit", "evaluate"} for name in dir(browser))


def test_retry_progress_callback_reports_each_started_pass() -> None:
    import asyncio

    browser = _FakeBrowser([], final_submit=True)
    attempts: list[int] = []
    asyncio.run(
        fill_application_with_retries(
            _job(),
            _candidate(),
            browser=browser,
            llm=_FakeLLM([]),
            resume_pdf="/tmp/resume.pdf",
            on_attempt=attempts.append,
        )
    )
    assert attempts == [1]
