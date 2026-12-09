"""Site account access: reuse, create, transient retry, mailbox recovery. Passwords live only in the Keychain."""

from __future__ import annotations

import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal, Protocol

from job_automation.forms.page import PagePort

Purpose = Literal["verification", "recovery"]


class MailNotAuthorized(Exception):
    """The mailbox has not been authorized on this machine yet."""


class AccountStore(Protocol):
    def account(self, site: str) -> tuple[str, str] | None: ...
    def save_account(self, site: str, email: str, keychain_ref: str) -> None: ...


class CredentialStore(Protocol):
    def get(self, ref: str) -> str | None: ...
    def set(self, ref: str, secret: str) -> None: ...


class MailPort(Protocol):
    """Returns the code or link from the newest message the current site sent for this purpose, or None."""

    async def message(self, site: str, purpose: Purpose) -> str | None: ...


@dataclass(frozen=True, slots=True)
class Access:
    ok: bool
    reason: str = ""


class AccountService:
    def __init__(
        self, *, accounts: AccountStore, keys: CredentialStore, mail: MailPort, pause: Callable[[str], Awaitable[bool]]
    ) -> None:
        self.accounts, self.keys, self.mail, self.pause = accounts, keys, mail, pause

    async def _message(self, site: str, purpose: Purpose) -> str | None:
        """A first-time mailbox authorization pauses the whole run, then the same step is tried again."""
        try:
            return await self.mail.message(site, purpose)
        except MailNotAuthorized:
            if not await self.pause("MAIL_AUTHORIZATION"):
                return None
        try:
            return await self.mail.message(site, purpose)
        except MailNotAuthorized:
            return None

    async def _verify(self, site: str, page: PagePort) -> Access:
        code = await self._message(site, "verification")
        if code is None:
            return Access(False, "NO_VERIFICATION_MAIL")
        return Access(True) if await page.enter_code(code) else Access(False, "VERIFICATION_REJECTED")

    async def _recover(self, site: str, email: str, ref: str, page: PagePort) -> Access:
        if await page.auth("reset_request", email) != "ok":
            return Access(False, "RECOVERY_UNAVAILABLE")
        code = await self._message(site, "recovery")
        if code is None:
            return Access(False, "NO_RECOVERY_MAIL")
        fresh = secrets.token_urlsafe(18)
        if await page.auth("reset", email, fresh, code) != "ok":
            return Access(False, "RESET_FAILED")
        self.keys.set(ref, fresh)  # replaced only after the site accepted the reset
        return await self._login(site, email, ref, page, recover=False)

    async def _login(self, site: str, email: str, ref: str, page: PagePort, *, recover: bool = True) -> Access:
        secret = self.keys.get(ref)
        result = await page.auth("login", email, secret or "") if secret else "rejected"
        if result == "transient":  # one retry before any recovery
            result = await page.auth("login", email, secret or "")
        if result == "verify":
            return await self._verify(site, page)
        if result == "mfa":
            return Access(False, "MFA")
        if result == "ok":
            return Access(True)
        return await self._recover(site, email, ref, page) if recover else Access(False, "LOGIN_REJECTED")

    async def access(self, site: str, email: str, page: PagePort) -> Access:
        known = self.accounts.account(site)
        if known is not None:
            return await self._login(site, known[0], known[1], page)
        ref, secret = f"job-automation:{site}", secrets.token_urlsafe(18)
        result = await page.auth("register", email, secret)
        if result in ("ok", "verify"):  # saved only once the site accepted the account
            self.keys.set(ref, secret)
            self.accounts.save_account(site, email, ref)
        if result == "verify":
            return await self._verify(site, page)
        if result == "mfa":
            return Access(False, "MFA")
        return Access(True) if result == "ok" else Access(False, "REGISTER_REJECTED")
