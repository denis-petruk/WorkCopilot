"""Site account access: reuse, create, transient retry, mailbox recovery. Passwords live only in the Keychain."""

from __future__ import annotations

import secrets
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from job_automation.forms.application.toolbox import effective_auth_step, read_mail
from job_automation.forms.domain.page import AuthControl, AuthStepKind, PageSnapshot
from job_automation.forms.ports import (
    AccountStore,
    CredentialStore,
    MailNotAuthorized,
    MailPort,
    PageError,
    PagePort,
    Purpose,
)


@dataclass(frozen=True, slots=True)
class Access:
    ok: bool
    reason: str = ""


@dataclass
class _Visit:
    """One access attempt through the page's own auth controls."""

    site: str
    email: str
    ref: str
    has_account: bool
    page: PagePort

    def rejected(self) -> Access:
        return Access(False, "LOGIN_REJECTED" if self.has_account else "REGISTER_REJECTED")


def _pick_control(controls: Sequence[AuthControl], *kinds: str) -> AuthControl | None:
    for kind in kinds:
        found = next((c for c in controls if c.kind == kind), None)
        if found is not None:
            return found
    return None


def _visible(snap: PageSnapshot) -> list[AuthControl]:
    return [c for c in snap.auth_controls if c.visible]


def _unsupported(step: AuthStepKind) -> Access | None:
    """A second factor or an SSO-only page: nothing here gets past it."""
    if step == "secondary_mfa":
        return Access(False, "MFA")
    return Access(False, "SSO_ONLY") if step == "sso_only" else None


def _password_missing(snap: PageSnapshot, visit: _Visit) -> Access:
    """No password box to type into; one that is there but hidden is an error, never a place to type."""
    hidden = [c for c in snap.auth_controls if not c.visible and c.kind == "password"]
    if hidden:
        raise PageError("hidden_input", "login", hidden[0].id)
    return visit.rejected()


async def _press(page: PagePort, control: AuthControl) -> PageSnapshot:
    await page.click_auth(control.id)
    await page.wait_settle()
    return await page.snapshot()


async def _send_credentials(visit: _Visit, controls: Sequence[AuthControl], secret: str, button: AuthControl) -> None:
    page = visit.page
    for ctrl in controls:
        if ctrl.kind == "email" and visit.email:
            await page.fill_auth_control(ctrl.id, visit.email)
    for ctrl in controls:
        if ctrl.kind == "password":
            await page.fill_auth_control(ctrl.id, secret)
    await page.click_auth(button.id)
    await page.wait_settle()


async def _enter_email(visit: _Visit, snap: PageSnapshot) -> Access | PageSnapshot:
    """The first page of an email-then-password flow."""
    visible = _visible(snap)
    box = _pick_control(visible, "email")
    order = (
        ("submit_sign_in", "submit_continue")
        if visit.has_account
        else ("submit_continue", "submit_register", "submit_sign_in")
    )
    button = _pick_control(visible, *order)
    if box is None or button is None:
        return visit.rejected()
    await visit.page.fill_auth_control(box.id, visit.email)
    return await _press(visit.page, button)


class AccountService:
    def __init__(
        self, *, accounts: AccountStore, keys: CredentialStore, mail: MailPort, pause: Callable[[str], Awaitable[bool]]
    ) -> None:
        self.accounts, self.keys, self.mail, self.pause = accounts, keys, mail, pause

    def _save(self, site: str, email: str, ref: str, secret: str) -> None:
        self.keys.set(ref, secret)
        self.accounts.save_account(site, email, ref)

    async def _message(self, site: str, purpose: Purpose) -> str | None:
        try:
            return await read_mail(self.mail, self.pause, site, purpose)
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

    async def _verify_controls(self, site: str, page: PagePort, snap: PageSnapshot) -> Access:
        code = await self._message(site, "verification")
        if code is None:
            return Access(False, "NO_VERIFICATION_MAIL")
        box = _pick_control(_visible(snap), "code")
        submit = next((c for c in _visible(snap) if c.kind in ("submit_code", "submit_continue")), None)
        if box is None or submit is None:
            return Access(True) if await page.enter_code(code) else Access(False, "VERIFICATION_REJECTED")
        await page.fill_auth_control(box.id, code)
        step = effective_auth_step(await _press(page, submit))
        if step in ("code_entry", "secondary_mfa", "sso_only"):
            return Access(False, "MFA" if step == "secondary_mfa" else "VERIFICATION_REJECTED")
        return Access(True)

    async def _sign_in(self, visit: _Visit, snap: PageSnapshot) -> Access | PageSnapshot:
        visible = _visible(snap)
        if effective_auth_step(snap) == "register" and (switch := _pick_control(visible, "switch_sign_in")) is not None:
            return await _press(visit.page, switch)
        if _pick_control(visible, "password") is None:
            return _password_missing(snap, visit)
        secret = self.keys.get(visit.ref)
        if not secret:
            return await self._recover(visit.site, visit.email, visit.ref, visit.page)
        button = _pick_control(visible, "submit_sign_in", "submit_continue")
        if button is None:
            return visit.rejected()
        await _send_credentials(visit, visible, secret, button)
        after = await visit.page.snapshot()
        return visit.rejected() if effective_auth_step(after) == "sign_in" else after

    async def _register(self, visit: _Visit, snap: PageSnapshot) -> Access | PageSnapshot:
        visible = _visible(snap)
        if effective_auth_step(snap) == "sign_in" and (switch := _pick_control(visible, "switch_register")) is not None:
            return await _press(visit.page, switch)
        if _pick_control(visible, "password") is None:
            return _password_missing(snap, visit)
        button = _pick_control(visible, "submit_register", "submit_continue")
        if button is None:
            return visit.rejected()
        secret = f"A1!{secrets.token_urlsafe(16)}"
        try:
            await _send_credentials(visit, visible, secret, button)
        except BaseException:
            self._save(visit.site, visit.email, visit.ref, secret)
            raise
        after = await visit.page.snapshot()
        step = effective_auth_step(after)
        if (blocked := _unsupported(step)) is not None:
            return blocked
        if step != "code_entry" and (step != "none" or after.auth):
            return visit.rejected()
        self._save(visit.site, visit.email, visit.ref, secret)
        visit.has_account = True
        return after

    async def _access_controls(self, visit: _Visit, snap: PageSnapshot) -> Access:
        for _ in range(4):
            step = effective_auth_step(snap)
            if step == "none" and not snap.auth:
                return Access(True)
            if (blocked := _unsupported(step)) is not None:
                return blocked
            if step == "code_entry":
                return await self._verify_controls(visit.site, visit.page, snap)
            if step == "email_first":
                result = await _enter_email(visit, snap)
            elif visit.has_account:
                result = await self._sign_in(visit, snap)
            else:
                result = await self._register(visit, snap)
            if isinstance(result, Access):
                return result
            snap = result
        return visit.rejected()

    async def access(self, site: str, email: str, page: PagePort) -> Access:
        known = self.accounts.account(site)
        account_email, ref = known if known is not None else (email, f"job-automation:{site}")
        has_key = self.keys.get(ref) is not None
        if known is None and has_key and email:
            self.accounts.save_account(site, email, ref)

        snap = await page.snapshot()
        step = effective_auth_step(snap)
        if (blocked := _unsupported(step)) is not None:
            return blocked
        if step == "code_entry" and not snap.auth_controls:
            return await self._verify(site, page)
        has_account = known is not None or has_key
        if snap.auth_controls:
            return await self._access_controls(_Visit(site, account_email, ref, has_account, page), snap)
        if has_account:
            return await self._login(site, account_email, ref, page)
        return await self._sign_up(site, email, ref, page)

    async def _sign_up(self, site: str, email: str, ref: str, page: PagePort) -> Access:
        """Register on a page that exposes no auth controls."""
        secret = secrets.token_urlsafe(18)
        try:
            result = await page.auth("register", email, secret)
        except BaseException:  # the click may have created the account: keep the credential, so resume logs in (D4)
            self._save(site, email, ref, secret)
            raise
        if result in ("ok", "verify"):  # saved only once the site accepted the account
            self._save(site, email, ref, secret)
        if result == "verify":
            return await self._verify(site, page)
        if result == "mfa":
            return Access(False, "MFA")
        return Access(True) if result == "ok" else Access(False, "REGISTER_REJECTED")
