"""Windowed Chrome behind ``PagePort``. The page is read as data; only fixed actions are exposed."""

from __future__ import annotations

import re
from collections.abc import Awaitable
from pathlib import Path
from typing import Any, Literal, TypeVar

from patchright.async_api import Error as BrowserError
from patchright.async_api import Page
from patchright.async_api import TimeoutError as BrowserTimeoutError
from patchright.async_api import async_playwright as start_runtime

from job_automation.forms.domain.page import FormField, PageSnapshot, detect_challenge
from job_automation.forms.ports import PageError, PageErrorCode, PageStep

_SNAPSHOT = """() => {
  const out = [];
  document.querySelectorAll('input,select,textarea').forEach((el, n) => {
    if (['hidden', 'submit', 'button', 'password'].includes(el.type)) return;
    el.dataset.jaId = el.dataset.jaId || ('f' + n);
    const box = ['checkbox', 'radio'].includes(el.type);
    const lab = (el.id && document.querySelector(`label[for="${CSS.escape(el.id)}"]`)) || el.closest('label');
    out.push({
      id: el.dataset.jaId, kind: el.type === 'file' ? 'file' : box ? 'checkbox'
        : el.tagName === 'SELECT' ? 'select' : el.tagName === 'TEXTAREA' ? 'textarea' : 'text',
      label: ((lab && lab.innerText) || el.getAttribute('aria-label') || el.placeholder || el.name || '').trim(),
      required: el.required || el.getAttribute('aria-required') === 'true',
      options: el.tagName === 'SELECT' ? [...el.options].map(o => o.text.trim()).filter(t => t) : [],
      value: box ? String(el.checked) : el.type === 'file' ? (el.files[0] ? el.files[0].name : '')
        : el.tagName === 'SELECT' ? (el.value ? el.selectedOptions[0].text.trim() : '')
        : el.value,
      error: el.getAttribute('aria-invalid') === 'true',
      message: el.validationMessage || [el.getAttribute('aria-errormessage'), el.getAttribute('aria-describedby')]
        .flatMap(n => (n || '').split(' ')).map(n => document.getElementById(n)).filter(e => e)
        .map(e => e.innerText).join(' ').slice(0, 500),
    });
  });
  const marks = [...document.querySelectorAll('[id],[class]')].flatMap(e => [e.id, ...e.classList])
    .filter(t => /captcha|challenge|turnstile|cf-/i.test(t));
  const buttons = [...document.querySelectorAll('button,input[type=submit]')]
    .map(b => (b.innerText || b.value || '').trim());
  return {
    fields: out, markers: marks, frames: [...document.querySelectorAll('iframe')].map(f => f.src),
    buttons, auth: !!document.querySelector('input[type=password]'),
  };
}"""
_FINAL = re.compile(r"submit|apply", re.IGNORECASE)
_NEXT = re.compile(r"next|continue|save", re.IGNORECASE)
_AUTH_BUTTON = re.compile(r"sign|log|create|register|reset|continue|submit", re.IGNORECASE)
_DONE = re.compile(r"thank you|application (was )?(received|submitted|sent)", re.IGNORECASE)


T = TypeVar("T")


def _page_error(exc: BaseException, step: PageStep, field_id: str | None = None) -> PageError:
    """Map a vendor error to a typed one; the vendor text (which may echo a typed value) is dropped."""
    code: PageErrorCode = "browser_error"
    if isinstance(exc, BrowserTimeoutError):
        code = "browser_timeout"
    elif "closed" in str(exc).casefold():
        code = "target_closed"
    return PageError(code, step, field_id)


async def _guard(call: Awaitable[T], step: PageStep, field_id: str | None = None) -> T:
    """Await a Patchright call; the PageError is raised after the handler so it keeps no context or cause."""
    failure: PageError | None = None
    try:
        return await call
    except BrowserError as exc:
        failure = _page_error(exc, step, field_id)
    raise failure


async def _settle(page: Page, step: PageStep, state: Literal["domcontentloaded", "load"] = "domcontentloaded") -> None:
    """Wait for the DOM with a bounded timeout (a timeout is fine); any other browser error is a PageError."""
    failure: PageError | None = None
    try:
        await page.wait_for_load_state(state, timeout=5_000)
        return
    except BrowserTimeoutError:
        return
    except BrowserError as exc:
        failure = _page_error(exc, step)
    raise failure


class ChromePage:
    def __init__(self, page: Page) -> None:
        self.page = page

    @classmethod
    async def launch(cls, url: str, profile: Path) -> tuple[ChromePage, Any]:
        """A visible Chrome window with a private profile so the human can take over the live tab."""
        runtime = await start_runtime().start()
        context = None
        try:
            context = await runtime.chromium.launch_persistent_context(
                str(profile), channel="chrome", headless=False, no_viewport=True
            )
            page = context.pages[0] if context.pages else await context.new_page()
            await _guard(page.goto(url, wait_until="domcontentloaded", timeout=30_000), "navigate")
        except BaseException:
            if context is not None:
                await context.close()
            await runtime.stop()
            raise
        return cls(page), runtime

    async def snapshot(self) -> PageSnapshot:
        failure: PageError | None = None
        for attempt in range(4):
            destroyed = False
            try:
                raw = await self.page.evaluate(_SNAPSHOT)
            except BrowserError as exc:
                if "Execution context was destroyed" not in str(exc):
                    failure = _page_error(exc, "snapshot")
                    break
                destroyed = True
            if destroyed:  # waited outside the handler so a PageError keeps no context
                if attempt < 3:
                    try:
                        await _settle(self.page, "snapshot", "load")
                    except PageError as err:
                        failure = err
                        break
                continue
            buttons: list[str] = raw["buttons"]
            final = any(_FINAL.search(b) for b in buttons) and not any(_NEXT.search(b) for b in buttons)
            return PageSnapshot(
                fields=tuple(FormField(**{**f, "options": tuple(f["options"])}) for f in raw["fields"]),
                frames=tuple(raw["frames"]), markers=tuple(raw["markers"]), final=final, auth=bool(raw["auth"]),
            )  # fmt: skip
        raise failure or PageError("browser_error", "snapshot")

    async def fill(self, field_id: str, value: str) -> None:
        target = self.page.locator(f'[data-ja-id="{field_id}"]')
        kind = await _guard(
            target.evaluate("e => /^(checkbox|radio)$/.test(e.type) ? 'checkbox' : e.tagName.toLowerCase()"),
            "fill", field_id,
        )  # fmt: skip
        if kind == "checkbox":
            await _guard(target.set_checked(value == "true"), "fill", field_id)
        elif kind == "select":
            await _guard(target.select_option(label=value), "fill", field_id)
        else:
            await _guard(target.fill(value), "fill", field_id)

    async def upload(self, field_id: str, path: str) -> None:
        await _guard(self.page.locator(f'[data-ja-id="{field_id}"]').set_input_files(path), "upload", field_id)
        await _settle(self.page, "upload")

    async def _click(self, pattern: re.Pattern[str]) -> None:
        await _guard(self.page.get_by_role("button", name=pattern).first.click(), "click")

    async def advance(self) -> None:
        await self._click(_NEXT)
        await _settle(self.page, "click")

    async def submit(self) -> None:
        await self._click(_FINAL)

    async def submitted(self) -> bool:
        failure: PageError | None = None
        try:
            await self.page.get_by_text(_DONE).first.wait_for(timeout=15_000)
        except BrowserTimeoutError:  # no confirmation seen is an answer; a closed page is an error
            return False
        except BrowserError as exc:
            failure = _page_error(exc, "snapshot")
        if failure is not None:
            raise failure
        return True

    async def captcha_status(self) -> Literal["success", "unclear"]:
        """Success only when no challenge signal remains on the live page; anything else stays paused."""
        return "unclear" if detect_challenge(await self.snapshot()) else "success"

    async def auth(
        self, step: Literal["login", "register", "reset_request", "reset"], email: str, secret: str = "", code: str = ""
    ) -> Literal["ok", "transient", "rejected", "verify", "mfa"]:
        page = self.page
        if email and step != "reset":
            mail = page.locator("input[type=email],input[name*=mail i],input[id*=mail i]").first
            await _guard(mail.fill(email), "login")
        for box in await _guard(page.locator("input[type=password]").all(), "login"):
            await _guard(box.fill(secret), "login")
        if code:
            await _guard(page.locator("input[name*=code i],input[name*=token i]").first.fill(code), "code_entry")
        await _guard(page.get_by_role("button", name=_AUTH_BUTTON).first.click(), "login")
        await _settle(page, "login")
        text = (await _guard(page.inner_text("body"), "login")).casefold()
        if re.search(r"two-factor|authenticator app|2-step|multi-factor", text):
            return "mfa"
        if re.search(r"verification code|verify your email|check your (email|inbox)", text):
            return "verify"
        if re.search(r"try again later|something went wrong|temporarily", text):
            return "transient"
        if step == "reset_request":
            return "ok" if re.search(r"sent|check your", text) else "rejected"
        pw_count = await _guard(page.locator("input[type=password]").count(), "login")
        still_asking = pw_count and step in ("login", "register")
        return "rejected" if still_asking else "ok"

    async def enter_code(self, code: str) -> bool:
        box = self.page.locator("input[name*=code i],input[name*=token i],input[type=text]").first
        await _guard(box.fill(code), "code_entry")
        verify = self.page.get_by_role("button", name=re.compile(r"verify|confirm|continue|submit", re.I)).first
        await _guard(verify.click(), "code_entry")
        await _settle(self.page, "code_entry")
        body = await _guard(self.page.inner_text("body"), "code_entry")
        if re.search(r"invalid|incorrect|expired|wrong code", body.casefold()):
            return False
        return not await _guard(self.page.locator("input[name*=code i],input[name*=token i]").count(), "code_entry")
