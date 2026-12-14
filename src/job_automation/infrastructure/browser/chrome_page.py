"""Windowed Chrome behind ``PagePort``. The page is read as data; only fixed actions are exposed."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Awaitable
from pathlib import Path
from typing import Any, Literal, TypeVar

from patchright.async_api import Error as BrowserError
from patchright.async_api import Locator, Page
from patchright.async_api import TimeoutError as BrowserTimeoutError
from patchright.async_api import async_playwright as start_runtime

from job_automation.forms.domain.page import FormField, PageSnapshot, detect_challenge
from job_automation.forms.ports import PageError, PageErrorCode, PageStep

_MAX_TEXT = 200
_SNAPSHOT = """() => {
  const out = [];
  const idNum = e => { const m = /^f(\\d+)$/.exec(e.dataset.jaId || ''); return m ? Number(m[1]) : 0; };
  let seq = Math.max(window.__jaSeq || 0, ...[...document.querySelectorAll('[data-ja-id]')].map(idNum));
  const seen = new Set();
  const clean = s => (s || '').replace(/[\\x00-\\x1f\\x7f]/g, ' ').replace(/\\s+/g, ' ').trim().slice(0, __MAX_TEXT__);
  const named = el => clean((el.getAttribute('aria-labelledby') || '').split(/\\s+/)
    .map(i => { const n = i && document.getElementById(i); return n ? clean(n.textContent) : ''; })
    .filter(t => t).join(' '));
  document.querySelectorAll('input,select,textarea').forEach(el => {
    if (['hidden', 'submit', 'button', 'password'].includes(el.type)) return;
    if (!el.dataset.jaId || seen.has(el.dataset.jaId)) el.dataset.jaId = 'f' + (++seq);
    seen.add(el.dataset.jaId);
    window.__jaSeq = seq;
    const box = ['checkbox', 'radio'].includes(el.type);
    const lab = (el.id && document.querySelector(`label[for="${CSS.escape(el.id)}"]`)) || el.closest('label');
    const combo = el.tagName === 'INPUT' && (el.getAttribute('role') === 'combobox'
      || el.getAttribute('aria-haspopup') === 'listbox');
    let cached = null;
    try { cached = el.dataset.jaOptions ? JSON.parse(el.dataset.jaOptions) : null; } catch (e) { cached = null; }
    out.push({
      id: el.dataset.jaId, kind: el.type === 'file' ? 'file' : box ? 'checkbox'
        : el.tagName === 'SELECT' ? 'select' : el.tagName === 'TEXTAREA' ? 'textarea' : 'text',
      widget: combo ? 'combobox' : 'native',
      visible: !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length),
      cached_options: cached,
      label: named(el) || ((lab && lab.innerText) || el.getAttribute('aria-label') || el.placeholder
        || el.name || '').trim(),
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
}""".replace("__MAX_TEXT__", str(_MAX_TEXT))
_READ_OPTIONS = """(e, [max, cap, cache]) => {
  const id = e.getAttribute('aria-controls') || e.getAttribute('aria-owns');
  const scope = (id && document.getElementById(id)) || document;
  const texts = [...scope.querySelectorAll('[role=option]')].slice(0, max)
    .map(o => (o.textContent || '').replace(/[\\x00-\\x1f\\x7f]/g, ' ').replace(/\\s+/g, ' ').trim().slice(0, cap))
    .filter(t => t);
  if (cache) e.dataset.jaOptions = JSON.stringify(texts);
  return texts;
}"""
_PROBE_TIMEOUT_MS = 1500
_PROBE_BUDGET_MS = 15000
_MAX_PROBES = 30
_SELECT_TIMEOUT_MS = 3000
_SELECT_RETRIES = 1
_MAX_OPTIONS = 500
_FINAL = re.compile(r"submit|apply", re.IGNORECASE)
_NEXT = re.compile(r"next|continue|save", re.IGNORECASE)
_AUTH_BUTTON = re.compile(r"sign|log|create|register|reset|continue|submit", re.IGNORECASE)
_DONE = re.compile(r"thank you|application (was )?(received|submitted|sent)", re.IGNORECASE)


T = TypeVar("T")
_ADAPTER_KEYS = ("widget", "visible", "cached_options")


def _norm(text: str) -> str:
    return " ".join(text.casefold().split())


def _form_row(row: dict[str, Any]) -> dict[str, Any]:
    """Adapter-private keys never reach ``FormField``."""
    return {k: v for k, v in row.items() if k not in _ADAPTER_KEYS}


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
            rows = await self._with_options(raw["fields"])
            return PageSnapshot(
                fields=tuple(FormField(**{**_form_row(f), "options": tuple(f["options"])}) for f in rows),
                frames=tuple(raw["frames"]), markers=tuple(raw["markers"]), final=final, auth=bool(raw["auth"]),
            )  # fmt: skip
        raise failure or PageError("browser_error", "snapshot")

    async def _with_options(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Comboboxes with 1..``_MAX_OPTIONS`` options become selects; probing is capped by count and time."""
        started, probes = time.monotonic(), 0
        out: list[dict[str, Any]] = []
        for row in rows:
            if row.get("widget") == "combobox" and row.get("visible"):
                options = row.get("cached_options")
                if options is None and probes < _MAX_PROBES and (time.monotonic() - started) * 1000 < _PROBE_BUDGET_MS:
                    probes += 1
                    options = list(await self._probe_options(row["id"]))
                options = options or []
                shown = 0 < len(options) <= _MAX_OPTIONS
                row = {**row, "kind": "select" if shown else "text", "options": options if shown else []}
            out.append(row)
        return out

    async def _escape(self) -> None:
        try:
            await self.page.keyboard.press("Escape")
        except BrowserError:
            return

    async def _options_selector(self, target: Locator, field_id: str) -> str:
        scope = await _guard(
            target.evaluate("e => e.getAttribute('aria-controls') || e.getAttribute('aria-owns') || ''"),
            "fill", field_id,
        )  # fmt: skip
        return f"[id={json.dumps(scope)}] [role=option]" if scope else "[role=option]"

    async def _read_options(self, target: Locator, field_id: str, timeout: int, cache: bool) -> list[str]:
        """Wait (bounded) for options in the combobox's listbox scope and read their texts; timeout gives ``[]``."""
        selector = await self._options_selector(target, field_id)
        texts: list[str] = []
        try:
            await self.page.locator(selector).first.wait_for(timeout=timeout)
            texts = await target.evaluate(_READ_OPTIONS, [_MAX_OPTIONS + 1, _MAX_TEXT, cache])
        except BrowserError:
            texts = []
        if cache and not texts:
            await _guard(target.evaluate("e => { e.dataset.jaOptions = '[]'; }"), "snapshot", field_id)
        return texts

    async def _probe_options(self, field_id: str) -> tuple[str, ...]:
        """Open the combobox, read its options, always Escape. Any failure degrades to no options."""
        try:
            target = await self._locate(field_id, "snapshot")
            await target.click(timeout=_PROBE_TIMEOUT_MS)
            texts = await self._read_options(target, field_id, _PROBE_TIMEOUT_MS, True)
        except (BrowserError, PageError):
            texts = []
        await self._escape()
        return tuple(texts)

    async def _shown(self, target: Locator, field_id: str) -> str:
        """Read the committed combobox selection (never the typed filter text in an open or editable input)."""
        shown = await _guard(
            target.evaluate(
                "e => { if (e.getAttribute('aria-expanded') === 'true') return '';"
                " let box = e.parentElement;"
                " for (let depth = 0; box && depth < 4; depth++, box = box.parentElement) {"
                " if (box.querySelectorAll('[role=combobox]').length > 1) break;"
                " const sv = box.querySelector("
                "'[class*=\"singleValue\" i],[class*=\"single-value\" i]');"
                " if (sv && (sv.textContent || '').trim()) return sv.textContent;"
                " const hidden = box.querySelector('input[type=hidden]');"
                " if (hidden && hidden.value) return hidden.value; }"
                " return e.readOnly ? (e.value || '') : ''; }"
            ),
            "fill", field_id,
        )  # fmt: skip
        return _norm(shown)

    async def _select_combobox(self, target: Locator, field_id: str, value: str) -> None:
        wanted = _norm(value)
        if await self._shown(target, field_id) == wanted:
            return
        failure: PageError | None = None
        editable = await _guard(target.evaluate("e => !e.readOnly"), "fill", field_id)
        for _ in range(1 + _SELECT_RETRIES):
            await _guard(target.click(timeout=_SELECT_TIMEOUT_MS), "fill", field_id)
            if editable:
                await _guard(target.fill(value), "fill", field_id)
            texts = await self._read_options(target, field_id, _SELECT_TIMEOUT_MS, False)
            normed = [_norm(t) for t in texts]
            exact = [i for i, t in enumerate(normed) if t == wanted]
            prefix = [i for i, t in enumerate(normed) if t.startswith(wanted)]
            hit = exact[0] if exact else prefix[0] if len(prefix) == 1 else None
            if hit is None:
                failure = PageError("option_not_found", "fill", field_id)
                break
            selector = await self._options_selector(target, field_id)
            await _guard(self.page.locator(selector).nth(hit).click(timeout=_SELECT_TIMEOUT_MS), "fill", field_id)
            if await self._shown(target, field_id) == normed[hit]:
                return
            failure = PageError("option_not_selected", "fill", field_id)
        if editable:
            await _guard(target.fill(""), "fill", field_id)
        await self._escape()
        raise failure  # type: ignore[misc]

    async def _locate(self, field_id: str, step: PageStep) -> Locator:
        """The one node carrying this id; zero or several is a typed, value-free error (never ``.first``)."""
        matches = await _guard(self.page.locator(f'[data-ja-id="{field_id}"]').all(), step, field_id)
        if len(matches) != 1:
            raise PageError("field_missing" if not matches else "field_ambiguous", step, field_id)
        return matches[0]

    async def fill(self, field_id: str, value: str) -> None:
        target = await self._locate(field_id, "fill")
        kind = await _guard(
            target.evaluate(
                "e => /^(checkbox|radio)$/.test(e.type) ? 'checkbox' : e.tagName === 'INPUT' && "
                "(e.getAttribute('role') === 'combobox' || e.getAttribute('aria-haspopup') === 'listbox') "
                "? 'combobox' : e.tagName.toLowerCase()"
            ),
            "fill", field_id,
        )  # fmt: skip
        if kind == "combobox":
            await self._select_combobox(target, field_id, value)
        elif kind == "checkbox":
            await _guard(target.set_checked(value == "true"), "fill", field_id)
        elif kind == "select":
            await _guard(target.select_option(label=value), "fill", field_id)
        else:
            await _guard(target.fill(value), "fill", field_id)

    async def upload(self, field_id: str, path: str) -> None:
        target = await self._locate(field_id, "upload")
        await _guard(target.set_input_files(path), "upload", field_id)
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
