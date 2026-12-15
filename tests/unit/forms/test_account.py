"""AccountService: a failed registration saves nothing."""

from __future__ import annotations

import asyncio
from typing import Literal, cast

import pytest

from job_automation.benchmarks.forms import HtmlPage
from job_automation.forms.application.account import AccountService
from job_automation.forms.domain.page import AuthControl, AuthStepKind, PageSnapshot
from job_automation.forms.ports import PageError, PagePort, Purpose


class _Accounts:
    def __init__(self) -> None:
        self.saved: dict[str, tuple[str, str]] = {}

    def account(self, site: str) -> tuple[str, str] | None:
        return self.saved.get(site)

    def save_account(self, site: str, email: str, keychain_ref: str) -> None:
        self.saved[site] = (email, keychain_ref)


class _Keys(dict[str, str]):
    def set(self, ref: str, secret: str) -> None:
        self[ref] = secret


class _NoMail:
    async def message(self, site: str, purpose: Purpose) -> str | None:
        return None


async def _no_pause(_: str) -> bool:
    return False


@pytest.mark.parametrize("result", ["rejected", "mfa"])
def test_failed_registration_saves_nothing_and_registers_again(result: str) -> None:
    """S09-03"""
    accounts, keys = _Accounts(), _Keys()
    service = AccountService(accounts=accounts, keys=keys, mail=_NoMail(), pause=_no_pause)
    first = HtmlPage(["<form></form>"], auth_results={"register": [result]})
    assert not asyncio.run(service.access("jobs.example.test", "mina@example.test", first)).ok
    assert accounts.saved == {} and keys == {}
    again = HtmlPage(["<form></form>"])
    assert asyncio.run(service.access("jobs.example.test", "mina@example.test", again)).ok
    assert [c[0] for c in again.auth_calls] == ["register"] and "jobs.example.test" in accounts.saved


class _RaisingPage:
    """Registration click raises PageError; later logins succeed."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def snapshot(self) -> PageSnapshot:
        return PageSnapshot()

    async def auth(self, action: str, *args: str) -> str:
        self.calls.append(action)
        if action == "register":
            raise PageError("browser_error", "click")
        return "ok"


def test_credential_saved_when_register_click_raises_then_login_not_register() -> None:
    """FIX-R2-02 (D4): the credential outlives a PageError at register, so a resume logs in instead of registering."""
    accounts, keys = _Accounts(), _Keys()
    service = AccountService(accounts=accounts, keys=keys, mail=_NoMail(), pause=_no_pause)
    page = _RaisingPage()
    with pytest.raises(PageError):
        asyncio.run(service.access("jobs.example.test", "mina@example.test", cast(PagePort, page)))
    assert "jobs.example.test" in accounts.saved and keys
    assert asyncio.run(service.access("jobs.example.test", "mina@example.test", cast(PagePort, page))).ok
    assert page.calls == ["register", "login"]


class _CountingMail:
    def __init__(self, code: str | None = "482913") -> None:
        self.code = code
        self.calls: list[tuple[str, Purpose]] = []

    async def message(self, site: str, purpose: Purpose) -> str | None:
        self.calls.append((site, purpose))
        return self.code


class _TwoStepAuthPage:
    def __init__(self, snapshots: list[PageSnapshot]) -> None:
        self.snapshots = snapshots
        self.index = 0
        self.filled: list[tuple[str, str]] = []
        self.clicked: list[str] = []
        self.hidden_password_fills = 0
        self.auth_calls: list[str] = []

    async def snapshot(self) -> PageSnapshot:
        return self.snapshots[min(self.index, len(self.snapshots) - 1)]

    async def fill_auth_control(self, control_id: str, value: str) -> None:
        for ctrl in self.snapshots[min(self.index, len(self.snapshots) - 1)].auth_controls:
            if ctrl.id == control_id and ctrl.kind == "password" and not ctrl.visible:
                self.hidden_password_fills += 1
                raise PageError("hidden_input", "login", control_id)
        self.filled.append((control_id, value))

    async def click_auth(self, control_id: str) -> None:
        self.clicked.append(control_id)
        if control_id in ("si", "cont"):
            self.index += 1

    async def wait_settle(self, timeout_ms: int = 4000) -> None:
        return None

    async def enter_code(self, code: str) -> bool:
        return False

    async def auth(
        self, step: Literal["login", "register", "reset_request", "reset"], email: str, secret: str = "", code: str = ""
    ) -> Literal["ok", "transient", "rejected", "verify", "mfa"]:
        self.auth_calls.append(step)
        return "ok"


def test_keychain_existing_credential_reused_on_email_first_to_signin() -> None:  # S36-01, R2-F10
    accounts, keys, mail = _Accounts(), _Keys(), _CountingMail()
    keys["job-automation:jobs.example.test"] = "SavedKeychainPass!9"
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
    form = PageSnapshot(auth=False, auth_step="none")
    page = _TwoStepAuthPage([email_first, sign_in, form])
    service = AccountService(accounts=accounts, keys=keys, mail=mail, pause=_no_pause)

    res = asyncio.run(service.access("jobs.example.test", "mina@example.test", cast(PagePort, page)))
    assert res.ok is True
    assert keys["job-automation:jobs.example.test"] == "SavedKeychainPass!9"
    assert accounts.saved["jobs.example.test"] == ("mina@example.test", "job-automation:jobs.example.test")
    assert "cr" not in page.clicked and "register" not in page.auth_calls
    assert page.hidden_password_fills == 0
    assert ("pw", "SavedKeychainPass!9") in page.filled


@pytest.mark.parametrize(
    ("step", "expected_reason", "controls"),
    [
        (
            "secondary_mfa",
            "MFA",
            (
                AuthControl(id="otp", kind="code", label="Authenticator code", visible=True),
                AuthControl(id="ver", kind="submit_code", label="Verify", visible=True),
            ),
        ),
        (
            "sso_only",
            "SSO_ONLY",
            (AuthControl(id="sso", kind="sso", label="Sign in with Google", visible=True),),
        ),
    ],
)
def test_secondary_mfa_and_sso_only_park_fail_closed(
    step: AuthStepKind, expected_reason: str, controls: tuple[AuthControl, ...]
) -> None:  # S36-03
    accounts, keys, mail = _Accounts(), _Keys(), _CountingMail()
    page = _TwoStepAuthPage([PageSnapshot(auth=True, auth_step=step, auth_controls=controls)])
    service = AccountService(accounts=accounts, keys=keys, mail=mail, pause=_no_pause)

    res = asyncio.run(service.access("jobs.example.test", "mina@example.test", cast(PagePort, page)))
    assert res.ok is False and res.reason == expected_reason
    assert mail.calls == []
    assert accounts.saved == {} and keys == {}
    assert page.auth_calls == [] and page.clicked == []
