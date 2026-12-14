"""AccountService: a failed registration saves nothing."""

from __future__ import annotations

import asyncio
from typing import cast

import pytest

from job_automation.benchmarks.forms import HtmlPage
from job_automation.forms.application.account import AccountService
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
