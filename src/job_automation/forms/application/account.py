"""Site account access: reuse, create, transient retry, mailbox recovery. Passwords live only in the Keychain."""

from __future__ import annotations

import secrets
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from job_automation.forms.application.toolbox import effective_auth_step
from job_automation.forms.domain.page import AuthControl, PageSnapshot
from job_automation.forms.ports import (
    AccountStore,
    CredentialStore,
    MailNotAuthorized,
    MailPort,
    PageError,
    PagePort,
    Purpose,
)


def _pick_control(controls: Sequence[AuthControl], *kinds: str) -> AuthControl | None:
    for kind in kinds:
        found = next((c for c in controls if c.kind == kind), None)
        if found is not None:
            return found
    return None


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

    async def _verify_controls(self, site: str, page: PagePort, snap: PageSnapshot) -> Access:
        code = await self._message(site, "verification")
        if code is None:
            return Access(False, "NO_VERIFICATION_MAIL")
        vis_codes = [c for c in snap.auth_controls if c.visible and c.kind == "code"]
        submit = next(
            (c for c in snap.auth_controls if c.visible and c.kind in ("submit_code", "submit_continue")),
            None,
        )
        if vis_codes and submit is not None:
            await page.fill_auth_control(vis_codes[0].id, code)
            await page.click_auth(submit.id)
            await page.wait_settle()
            after = await page.snapshot()
            step = effective_auth_step(after)
            if step in ("code_entry", "secondary_mfa", "sso_only"):
                return Access(False, "MFA" if step == "secondary_mfa" else "VERIFICATION_REJECTED")
            return Access(True)
        return Access(True) if await page.enter_code(code) else Access(False, "VERIFICATION_REJECTED")

    async def _access_controls(
        self, site: str, email: str, ref: str, has_account: bool, page: PagePort, snap: PageSnapshot
    ) -> Access:
        for _ in range(4):
            step = effective_auth_step(snap)
            if step == "none" and not snap.auth:
                return Access(True)
            if step == "secondary_mfa":
                return Access(False, "MFA")
            if step == "sso_only":
                return Access(False, "SSO_ONLY")
            if step == "code_entry":
                return await self._verify_controls(site, page, snap)

            visible = [c for c in snap.auth_controls if c.visible]
            hidden_pw = [c for c in snap.auth_controls if not c.visible and c.kind == "password"]
            vis_email = [c for c in visible if c.kind == "email"]
            vis_pw = [c for c in visible if c.kind == "password"]

            if step == "email_first":
                btn = (
                    _pick_control(visible, "submit_sign_in", "submit_continue")
                    if has_account
                    else _pick_control(visible, "submit_continue", "submit_register", "submit_sign_in")
                )
                if not vis_email or btn is None:
                    return Access(False, "LOGIN_REJECTED" if has_account else "REGISTER_REJECTED")
                await page.fill_auth_control(vis_email[0].id, email)
                await page.click_auth(btn.id)
                await page.wait_settle()
                snap = await page.snapshot()
                continue

            if has_account:
                if step == "register" and (sw := _pick_control(visible, "switch_sign_in")) is not None:
                    await page.click_auth(sw.id)
                    await page.wait_settle()
                    snap = await page.snapshot()
                    continue
                if not vis_pw:
                    if hidden_pw:
                        raise PageError("hidden_input", "login", hidden_pw[0].id)
                    return Access(False, "LOGIN_REJECTED")
                secret = self.keys.get(ref)
                if not secret:
                    return await self._recover(site, email, ref, page)
                btn = _pick_control(visible, "submit_sign_in", "submit_continue")
                if btn is None:
                    return Access(False, "LOGIN_REJECTED")
                for ctrl in vis_email:
                    if email:
                        await page.fill_auth_control(ctrl.id, email)
                for ctrl in vis_pw:
                    await page.fill_auth_control(ctrl.id, secret)
                await page.click_auth(btn.id)
                await page.wait_settle()
                snap = await page.snapshot()
                if effective_auth_step(snap) == "sign_in":
                    return Access(False, "LOGIN_REJECTED")
                continue

            if step == "sign_in" and (sw := _pick_control(visible, "switch_register")) is not None:
                await page.click_auth(sw.id)
                await page.wait_settle()
                snap = await page.snapshot()
                continue
            if not vis_pw:
                if hidden_pw:
                    raise PageError("hidden_input", "login", hidden_pw[0].id)
                return Access(False, "REGISTER_REJECTED")
            btn = _pick_control(visible, "submit_register", "submit_continue")
            if btn is None:
                return Access(False, "REGISTER_REJECTED")
            secret = f"A1!{secrets.token_urlsafe(16)}"
            try:
                for ctrl in vis_email:
                    if email:
                        await page.fill_auth_control(ctrl.id, email)
                for ctrl in vis_pw:
                    await page.fill_auth_control(ctrl.id, secret)
                await page.click_auth(btn.id)
                await page.wait_settle()
            except BaseException:
                self.keys.set(ref, secret)
                self.accounts.save_account(site, email, ref)
                raise
            snap = await page.snapshot()
            next_step = effective_auth_step(snap)
            if next_step == "secondary_mfa":
                return Access(False, "MFA")
            if next_step == "sso_only":
                return Access(False, "SSO_ONLY")
            if next_step == "code_entry" or (next_step == "none" and not snap.auth):
                self.keys.set(ref, secret)
                self.accounts.save_account(site, email, ref)
                has_account = True
                continue
            return Access(False, "REGISTER_REJECTED")
        return Access(False, "LOGIN_REJECTED" if has_account else "REGISTER_REJECTED")

    async def access(self, site: str, email: str, page: PagePort) -> Access:
        known = self.accounts.account(site)
        default_ref = f"job-automation:{site}"
        if known is not None:
            account_email, ref = known
            has_key = self.keys.get(ref) is not None
        else:
            account_email, ref = email, default_ref
            has_key = self.keys.get(ref) is not None
            if has_key and email:
                self.accounts.save_account(site, email, ref)

        snap = await page.snapshot()
        step = effective_auth_step(snap)
        if step == "secondary_mfa":
            return Access(False, "MFA")
        if step == "sso_only":
            return Access(False, "SSO_ONLY")
        if step == "code_entry" and not snap.auth_controls:
            return await self._verify(site, page)
        if snap.auth_controls:
            return await self._access_controls(site, account_email, ref, known is not None or has_key, page, snap)

        if known is not None or has_key:
            return await self._login(site, account_email, ref, page)
        secret = secrets.token_urlsafe(18)
        try:
            result = await page.auth("register", email, secret)
        except BaseException:  # the click may have created the account: keep the credential, so resume logs in (D4)
            self.keys.set(ref, secret)
            self.accounts.save_account(site, email, ref)
            raise
        if result in ("ok", "verify"):  # saved only once the site accepted the account
            self.keys.set(ref, secret)
            self.accounts.save_account(site, email, ref)
        if result == "verify":
            return await self._verify(site, page)
        if result == "mfa":
            return Access(False, "MFA")
        return Access(True) if result == "ok" else Access(False, "REGISTER_REJECTED")
