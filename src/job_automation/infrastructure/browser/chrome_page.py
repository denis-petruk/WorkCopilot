"""Windowed Chrome behind ``PagePort``. The page is read as data; only fixed actions are exposed."""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Awaitable
from pathlib import Path
from typing import Any, Literal, TypeVar
from urllib.parse import parse_qs, urlsplit

import pycountry
from patchright.async_api import Error as BrowserError
from patchright.async_api import Locator, Page, Response
from patchright.async_api import TimeoutError as BrowserTimeoutError
from patchright.async_api import async_playwright as start_runtime

from job_automation.forms.domain.page import (
    FormField,
    PageSnapshot,
    detect_challenge,
    has_sign_in_wording,
)
from job_automation.forms.ports import PageError, PageErrorCode, PageStep

_GREENHOUSE_HOST = re.compile(r"(?:job-)?boards(?:\.eu)?\.greenhouse\.io")
_GREENHOUSE_JOB_PATH = re.compile(r"/[A-Za-z0-9_-]+/jobs/[0-9]+")
_GREENHOUSE_EMBED = re.compile(r"[A-Za-z0-9_-]+/[0-9]+")  # board/posting of the embed form
_MAX_TEXT = 200
_NEXT_CONTROL = 'button[type="button" i],input[type="button" i],button:not([type]):not([form]):not(form button)'
_CHALLENGE_SIGNALS = """() => {
  const shown = e => {
    const box = e.getBoundingClientRect();
    return box.width > 0 && box.height > 0 && getComputedStyle(e).visibility === 'visible';
  };
  const markers = [...document.querySelectorAll('[id],[class]')]
    .filter(shown)
    .flatMap(e => [e.id, ...e.classList])
    .filter(t => /captcha|challenge|turnstile|cf-/i.test(t));
  const frames = [...document.querySelectorAll('iframe')].filter(shown).map(f => f.src);
  return { markers, frames };
}"""
# A combobox's committed display (never the typed filter text in an open or editable input), whitespace-collapsed.
_SHOWN = (
    "e => { if (e.getAttribute('aria-expanded') === 'true') return '';"
    " let box = e.parentElement;"
    " for (let depth = 0; box && depth < 4; depth++, box = box.parentElement) {"
    " if (box.querySelectorAll('[role=combobox]').length > 1) break;"
    " const sv = box.querySelector("
    "'[class*=\"singleValue\" i],[class*=\"single-value\" i]');"
    " if (sv && (sv.textContent || '').trim()) return sv.textContent.replace(/\\s+/g, ' ').trim();"
    " const hidden = box.querySelector('input[type=hidden]');"
    " if (hidden && hidden.value) return hidden.value.replace(/\\s+/g, ' ').trim(); }"
    " return e.readOnly ? (e.value || '').replace(/\\s+/g, ' ').trim() : ''; }"
)
_SNAPSHOT = """() => {
  const comboShown = __SHOWN__;
  const out = [];
  const idNum = (e, attr, prefix) => {
    const raw = e.dataset[attr] || '';
    const m = new RegExp('^' + prefix + '(\\\\d+)$').exec(raw);
    return m ? Number(m[1]) : 0;
  };
  let seq = Math.max(
    window.__jaSeq || 0,
    ...[...document.querySelectorAll('[data-ja-id]')].map(e => idNum(e, 'jaId', 'f')),
  );
  const seen = new Set();
  const clean = s => (s || '').replace(/[\\x00-\\x1f\\x7f]/g, ' ').replace(/\\s+/g, ' ').trim().slice(0, __MAX_TEXT__);
  const isVisible = el => {
    if (!el || el.type === 'hidden') return false;
    const st = window.getComputedStyle ? window.getComputedStyle(el) : null;
    if (st && (st.display === 'none' || st.visibility === 'hidden')) return false;
    return !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
  };
  const named = el => clean((el.getAttribute('aria-labelledby') || '').split(/\\s+/)
    .map(i => { const n = i && document.getElementById(i); return n ? clean(n.textContent) : ''; })
    .filter(t => t).join(' '));
  const fieldLabel = el => {
    const lab = (el.id && document.querySelector(`label[for="${CSS.escape(el.id)}"]`)) || el.closest('label');
    const fallback = (lab && lab.innerText) || el.getAttribute('aria-label') || el.placeholder || el.name || '';
    // An upload's own label is often just its button ("Attach"); the field name sits on the group wrapper.
    const group = el.type === 'file' && el.closest('[role="group"][aria-labelledby]');
    return named(el) || (group && named(group)) || clean(fallback);
  };
  let visibleNonAuthInputs = 0;
  document.querySelectorAll('input,select,textarea').forEach(el => {
    if (['hidden', 'submit', 'button', 'password'].includes(el.type)) return;
    const vis = isVisible(el);
    if (el.type !== 'file' && !vis) return;
    if (!el.dataset.jaId || seen.has(el.dataset.jaId)) el.dataset.jaId = 'f' + (++seq);
    seen.add(el.dataset.jaId);
    window.__jaSeq = seq;
    const box = ['checkbox', 'radio'].includes(el.type);
    // A radio's own label is one answer ("Yes"); the question is its group's legend.
    const group = el.type === 'radio' && el.closest('fieldset,[role=radiogroup],[role=group]');
    const legend = group && group.querySelector(':scope > legend');
    const question = group
      ? named(group) || clean((legend && legend.innerText) || group.getAttribute('aria-label') || '') : '';
    const own = fieldLabel(el);
    const label = question && question !== own ? clean(question.slice(0, 150) + ' — ' + own) : own;
    const meta = (label + ' ' + (el.name || '') + ' ' + (el.id || '') + ' ' + (el.autocomplete || '')).toLowerCase();
    if (vis && el.type !== 'file' && el.type !== 'email' && !/e-?mail|username|code|otp|token|passcode/.test(meta)) {
      visibleNonAuthInputs += 1;
    }
    const combo = el.tagName === 'INPUT' && (el.getAttribute('role') === 'combobox'
      || el.getAttribute('aria-haspopup') === 'listbox');
    let cached = null;
    try { cached = el.dataset.jaOptions ? JSON.parse(el.dataset.jaOptions) : null; } catch (e) { cached = null; }
    out.push({
      id: el.dataset.jaId, kind: el.type === 'file' ? 'file' : box ? 'checkbox'
        : el.tagName === 'SELECT' ? 'select' : el.tagName === 'TEXTAREA' ? 'textarea' : 'text',
      widget: combo ? 'combobox' : 'native',
      group: el.type === 'radio' ? el.name || '' : '',
      visible: vis,
      cached_options: cached,
      label,
      required: el.required || el.getAttribute('aria-required') === 'true',
      options: el.tagName === 'SELECT' ? [...el.options].map(o => o.text.trim()).filter(t => t) : [],
      value: box ? String(el.checked) : el.type === 'file' ? (el.files[0] ? el.files[0].name : '')
        : el.tagName === 'SELECT' ? (el.value ? el.selectedOptions[0].text.trim() : '')
        : combo ? ((s => el.dataset.jaChosen !== undefined && s === el.dataset.jaShown ? el.dataset.jaChosen : s)(
          comboShown(el)))
        : el.value,
      error: el.getAttribute('aria-invalid') === 'true',
      message: el.validationMessage || [el.getAttribute('aria-errormessage'), el.getAttribute('aria-describedby')]
        .flatMap(n => (n || '').split(' ')).map(n => document.getElementById(n)).filter(e => e)
        .map(e => e.innerText).join(' ').slice(0, 500),
    });
  });

  // A sign-in page: a password or code box, a sign-in button, or (on a page with no other input) an email
  // or Continue control beside sign-in wording. Such a form is set aside; nothing on it is typed or clicked.
  const inputs = [...document.querySelectorAll('input')];
  const elMeta = el => (
    (el.type || '') + ' ' + (el.name || '') + ' ' + (el.id || '') + ' '
    + (el.autocomplete || '') + ' ' + fieldLabel(el)
  ).toLowerCase();
  const textInput = el => !['hidden', 'submit', 'button', 'password', 'file', 'checkbox', 'radio'].includes(el.type);
  const hasVisiblePw = inputs.some(el => el.type === 'password' && isVisible(el));
  const hasVisibleCode = inputs.some(el => textInput(el) && isVisible(el) && (el.autocomplete === 'one-time-code'
    || /\\b(verification code|login code|one[- ]time|otp|passcode|security code|code|token)\\b/.test(elMeta(el))));
  const bodyText = clean(document.body ? document.body.innerText : '').slice(0, 1500);
  const authCue = new RegExp(
    '\\\\b(sign in|log in|login|create (?:an? )?account|register|sign up|'
    + 'verification code|login code|one[- ]time code|2fa|mfa|two[- ]factor|authenticator|single sign[- ]on|sso)\\\\b',
    'i',
  ).test(bodyText);
  const clickSel = 'button,input[type=submit],input[type=button],a[href],[role=button],[role=tab],[role=link]';
  const clickTexts = [...document.querySelectorAll(clickSel)].filter(isVisible)
    .map(el => clean(el.innerText || el.value || el.getAttribute('aria-label') || ''));
  const authButton = new RegExp(
    '\\\\b(sign in with|continue with|single sign[- ]on|sso|verify|confirm code|submit code|verify email|'
    + 'create\\\\s+(?:an?\\\\s+)?account|register|sign\\\\s*up|sign\\\\s*in|log\\\\s*in|login)\\\\b',
    'i',
  );
  const emailBox = inputs.some(el => textInput(el) && isVisible(el)
    && (el.type === 'email' || el.autocomplete === 'username' || /e-?mail/.test(elMeta(el))));
  const signIn = hasVisiblePw || hasVisibleCode || clickTexts.some(t => authButton.test(t))
    || (authCue && visibleNonAuthInputs === 0 && (emailBox || clickTexts.some(t => /\\bcontinue\\b|^next$/i.test(t))));

  const signals = (__CHALLENGE_SIGNALS__)();
  const buttonText = b => clean(named(b) || b.getAttribute('aria-label') || b.innerText || b.value);
  const buttons = [...document.querySelectorAll('button,input[type=submit],[role=button]')]
    .filter(isVisible).map(buttonText);
  const nextButtons = [...document.querySelectorAll('__NEXT_CONTROL__')].filter(isVisible).map(buttonText);
  const cues = [...document.querySelectorAll('h1,h2,h3,legend,[role=heading],[aria-current="step"]')]
    .filter(isVisible)
    .map(h => clean(h.innerText))
    .filter(Boolean);
  const stepSignature = cues.join(' ');
  if (bodyText) cues.push(bodyText);
  return {
    fields: out, ...signals, buttons, nextButtons, auth: signIn, cues,
    url: window.location?.href || '', step_signature: stepSignature,
  };
}""".replace("__MAX_TEXT__", str(_MAX_TEXT)).replace(
    "__NEXT_CONTROL__", _NEXT_CONTROL,
).replace("__CHALLENGE_SIGNALS__", _CHALLENGE_SIGNALS).replace("__SHOWN__", _SHOWN)
# Record a confirmed pick: React-Select clears its input after a pick, so the snapshot reads this back while the
# display still shows what the pick produced (a compact "+1" for "Canada +1"); a changed display reads as itself.
_REMEMBER_PICK = f"(e, v) => {{ e.dataset.jaChosen = v; e.dataset.jaShown = ({_SHOWN})(e); }}"
_FORGET_PICK = "e => { delete e.dataset.jaChosen; delete e.dataset.jaShown; }"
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
_PLACE_TIMEOUT_MS = 6000  # a geocoder answers slower than a fixed list
_MAX_OPTIONS = 500
_SUBMIT = re.compile(r"\bsubmit\b", re.IGNORECASE)
_APPLY = re.compile(r"^apply(?: now| for (?:this|the) (?:job|position))?$", re.IGNORECASE)
_NEXT = re.compile(r"^(?:next(?: step)?|continue|save (?:&|and) continue)$", re.IGNORECASE)
_COOKIE_BANNER = (
    '[id*="cookie" i]:has(button), [class*="cookie" i]:has(button), '
    '[role="dialog"]:has-text("cookie"):has(button)'
)
_COOKIE_ACCEPT = re.compile(r"^(?:accept all|got it|accept|agree)$", re.IGNORECASE)
_DONE = re.compile(r"thank you|application (was |has been )?(received|submitted|sent)", re.IGNORECASE)
_DONE_URL = re.compile(r"confirm|thank", re.IGNORECASE)
_CONFIRM_TIMEOUT_S = 15.0


T = TypeVar("T")
_ADAPTER_KEYS = ("widget", "cached_options")


def _norm(text: str) -> str:
    return " ".join(text.casefold().split())


_COUNTRY_SHORT = {"US": "usa", "GB": "uk"}


def _place_names(parts: list[str]) -> list[set[str]]:
    """For each of "region, country" after the city, every way a suggestion may write it."""
    try:
        country = pycountry.countries.lookup(parts[-1])
    except LookupError:
        return [{part} for part in parts]
    names = [getattr(country, key, "") for key in ("name", "official_name", "common_name", "alpha_3")]
    wanted = [{_norm(n) for n in (*names, _COUNTRY_SHORT.get(country.alpha_2, "")) if n}]
    regions = [r for r in pycountry.subdivisions if r.country_code == country.alpha_2]
    for part in parts[:-1]:
        forms = {part}
        for region in regions:
            found = {_norm(region.name), _norm(region.code.split("-")[-1])}
            if part in found:
                forms |= found
        wanted.append(forms)
    return wanted


def _same_place(wanted: str, offered: list[str]) -> int | None:
    """The one suggestion for this city whose region and country both match; none or several leaves it open."""
    city, *rest = [_norm(part) for part in wanted.split(",")]
    needed = _place_names(rest)
    hits = []
    for index, text in enumerate(offered):
        first, *others = [_norm(part) for part in text.split(",")]
        if first == city and all(forms & set(others) for forms in needed):
            hits.append(index)
    return hits[0] if len(hits) == 1 else None


def _unique_option(wanted: str, offered: list[str]) -> int | None:
    """The first exact match, else the only option that starts with the wanted text."""
    if wanted in offered:
        return offered.index(wanted)
    prefix = [i for i, t in enumerate(offered) if t.startswith(wanted)]
    return prefix[0] if len(prefix) == 1 else None


def _shows_choice(shown: str, chosen: str, options: list[str]) -> bool:
    """The committed display is the chosen label, or a letter-free whole token of it that no other option is.

    Greenhouse's phone country select shows only the dial code ("+1" for "Canada +1"). A wordy partial display
    ("No" after "No never", "Yes" after "Yes - I require sponsorship") stays unconfirmed: ``options`` may be the
    typed-filtered list, so it cannot prove the shorter answer is not also an option.
    """
    if shown == chosen:
        return True
    compact = bool(shown) and not any(ch.isalpha() for ch in shown)
    return compact and f" {shown} " in f" {chosen} " and shown not in options


def _greenhouse_destination(url: str) -> tuple[str, str] | None:
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme != "https" or not _GREENHOUSE_HOST.fullmatch(parts.netloc):
        return None
    if parts.netloc == "job-boards.greenhouse.io" and parts.path == "/embed/job_app":
        # the form of a board with its own careers site: the board and posting live in the query
        query = parse_qs(parts.query)
        board, token = query.get("for", []), query.get("token", [])
        if len(board) != 1 or len(token) != 1 or not _GREENHOUSE_EMBED.fullmatch(f"{board[0]}/{token[0]}"):
            return None
        return parts.netloc, f"{parts.path}?for={board[0]}&token={token[0]}"
    if not _GREENHOUSE_JOB_PATH.fullmatch(parts.path):
        return None
    return parts.netloc, parts.path


def _is_final(raw: dict[str, Any]) -> bool:
    buttons = raw["buttons"]
    # A job-description CTA labeled Apply is not a filled application.
    return any(_SUBMIT.search(b) for b in buttons) or (
        bool(raw["fields"]) and any(_APPLY.fullmatch(b) for b in buttons)
    )


def _signals(raw: dict[str, Any]) -> PageSnapshot:
    return PageSnapshot(frames=tuple(raw["frames"]), markers=tuple(raw["markers"]))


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


async def _settle(
    page: Page,
    step: PageStep,
    state: Literal["domcontentloaded", "load"] = "domcontentloaded",
    *,
    timeout_ms: int = 5_000,
) -> None:
    """Wait for the DOM with a bounded timeout (a timeout is fine); any other browser error is a PageError."""
    failure: PageError | None = None
    try:
        await page.wait_for_load_state(state, timeout=timeout_ms)
        return
    except BrowserTimeoutError:
        return
    except BrowserError as exc:
        failure = _page_error(exc, step)
    raise failure


async def _visible_all(locator: Locator, step: PageStep) -> tuple[list[Locator], int]:
    """Return all visible matches for ``locator`` alongside the total match count."""
    matches = await _guard(locator.all(), step)
    visible = [el for el in matches if await _guard(el.is_visible(), step)]
    return visible, len(matches)


class ChromePage:
    def __init__(self, page: Page, *, expected_greenhouse_url: str | None = None) -> None:
        self.page = page
        self._expected = _greenhouse_destination(expected_greenhouse_url) if expected_greenhouse_url else None
        self._rejected_navigation = False
        self._before_submit: tuple[str, frozenset[str]] | None = None
        if expected_greenhouse_url is not None:
            if self._expected is None:
                raise PageError("unexpected_destination", "navigate")
            page.on("response", self._record_main_response)

    def _record_main_response(self, response: Response) -> None:
        request = response.request
        if request.is_navigation_request() and request.frame == self.page.main_frame:
            self._rejected_navigation = response.status >= 400

    def _check_destination(self, step: PageStep) -> None:
        if self._expected is None:
            return
        if _greenhouse_destination(self.page.url) != self._expected:
            raise PageError("unexpected_destination", step)
        if self._rejected_navigation:
            raise PageError("navigation_rejected", step)

    async def _cookie_banners(self) -> list[Locator]:
        try:
            banners = await self.page.locator(_COOKIE_BANNER).all()
            return [banner for banner in banners[:20] if await banner.is_visible()]
        except Exception:
            return []

    async def _dismiss_cookie_banner(self) -> bool:
        """Try one visible, explicitly allowed button inside a cookie banner."""
        try:
            for banner in await self._cookie_banners():
                buttons = await banner.get_by_role("button", name=_COOKIE_ACCEPT).all()
                for button in buttons[:20]:
                    if await button.is_visible():
                        self._check_destination("click")
                        await button.click(timeout=1500)
                        return True
        except PageError:
            raise
        except Exception:
            return False
        return False

    @classmethod
    async def launch(cls, url: str, profile: Path) -> tuple[ChromePage, Any]:
        """A visible Chrome window with a private profile so the human can take over the live tab."""
        host = urlsplit(url).hostname or ""
        is_greenhouse = host == "greenhouse.io" or host.endswith(".greenhouse.io") or host == "grnh.se"
        if is_greenhouse and _greenhouse_destination(url) is None:
            raise PageError("unexpected_destination", "navigate")
        runtime = await start_runtime().start()
        context = None
        try:
            context = await runtime.chromium.launch_persistent_context(
                str(profile), channel="chrome", headless=False, no_viewport=True
            )
            page = context.pages[0] if context.pages else await context.new_page()
            adapter = cls(page, expected_greenhouse_url=url if is_greenhouse else None)
            response = await _guard(page.goto(url, wait_until="domcontentloaded", timeout=30_000), "navigate")
            adapter._check_destination("navigate")
            if is_greenhouse and (response is None or not 200 <= response.status < 300):
                raise PageError("navigation_rejected", "navigate")
        except BaseException:
            if context is not None:
                await context.close()
            await runtime.stop()
            raise
        return adapter, runtime

    async def _read_dom(self, script: str) -> dict[str, Any]:
        failure: PageError | None = None
        for attempt in range(4):
            self._check_destination("snapshot")
            try:
                raw: dict[str, Any] = await self.page.evaluate(script)
                self._check_destination("snapshot")
                return raw
            except BrowserError as exc:
                if "Execution context was destroyed" not in str(exc):
                    failure = _page_error(exc, "snapshot")
                    break
            if attempt < 3:
                await _settle(self.page, "snapshot", "load")
        raise failure or PageError("browser_error", "snapshot")

    async def snapshot(self) -> PageSnapshot:
        raw = await self._read_dom(_SNAPSHOT)
        signals = _signals(raw)
        if detect_challenge(signals):
            return signals  # Do not click a banner or probe fields while the human owns the page.
        banner = bool(await self._cookie_banners())
        if banner and await self._dismiss_cookie_banner():
            raw = await self._read_dom(_SNAPSHOT)
            signals = _signals(raw)
            if detect_challenge(signals):
                return signals
            banner = bool(await self._cookie_banners())
        auth = bool(raw.get("auth")) or has_sign_in_wording(tuple(str(c) for c in (raw.get("cues") or ())))
        rows = await self._with_options(raw["fields"])
        final = _is_final(raw)
        return PageSnapshot(
            fields=tuple(FormField(**{**_form_row(f), "options": tuple(f["options"])}) for f in rows),
            frames=signals.frames,
            markers=signals.markers,
            final=final,
            auth=auth,
            has_next_button=not final and any(_NEXT.fullmatch(b) for b in raw.get("nextButtons", ())),
            cookie_banner_survived=banner,
            url=str(raw.get("url") or ""),
            step_signature=str(raw.get("step_signature") or ""),
        )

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
            self._check_destination("snapshot")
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
        shown = await _guard(target.evaluate(_SHOWN), "fill", field_id)
        return _norm(shown)

    async def _select_combobox(self, target: Locator, field_id: str, value: str) -> None:
        wanted = _norm(value)
        if await self._shown(target, field_id) == wanted:
            await _guard(target.evaluate(_REMEMBER_PICK, value), "fill", field_id)
            return
        editable = await _guard(target.evaluate("e => !e.readOnly"), "fill", field_id)
        failure = await self._pick_once(target, field_id, value, editable)
        for _ in range(_SELECT_RETRIES):
            if failure is None or failure.code == "option_not_found":  # the list will not change on a second try
                break
            failure = await self._pick_once(target, field_id, value, editable)
        if failure is None:
            return
        await _guard(target.evaluate(_FORGET_PICK), "fill", field_id)
        if editable:
            self._check_destination("fill")
            await _guard(target.fill(""), "fill", field_id)
        await self._escape()
        raise failure

    async def _type_and_read(self, target: Locator, field_id: str, typed: str, timeout: int) -> list[str]:
        self._check_destination("fill")
        await _guard(target.fill(typed), "fill", field_id)
        return await self._read_options(target, field_id, timeout, False)

    async def _pick_once(self, target: Locator, field_id: str, value: str, editable: bool) -> PageError | None:
        """Open the list, click the matching option and check it stuck; the failure when it did not."""
        self._check_destination("fill")
        await _guard(target.click(timeout=_SELECT_TIMEOUT_MS), "fill", field_id)
        if editable:
            texts = await self._type_and_read(target, field_id, value, _SELECT_TIMEOUT_MS)
        else:
            texts = await self._read_options(target, field_id, _SELECT_TIMEOUT_MS, False)
        normed = [_norm(t) for t in texts]
        hit = _unique_option(_norm(value), normed)
        if hit is None and editable and "," in value:  # a place box: it suggests for the city name only
            city = value.split(",")[0].strip()
            texts = await self._type_and_read(target, field_id, city, _PLACE_TIMEOUT_MS)
            normed = [_norm(t) for t in texts]
            hit = _same_place(value, texts)
        if hit is None:
            return PageError(  # a type-ahead list derives from the typed value: its count only
                "option_not_found", "fill", field_id, option_count=len(texts), typeahead=bool(editable),
                options=() if editable else tuple(texts),
            )
        selector = await self._options_selector(target, field_id)
        self._check_destination("fill")
        await _guard(self.page.locator(selector).nth(hit).click(timeout=_SELECT_TIMEOUT_MS), "fill", field_id)
        if not _shows_choice(await self._shown(target, field_id), normed[hit], normed):
            return PageError("option_not_selected", "fill", field_id)
        await _guard(target.evaluate(_REMEMBER_PICK, value), "fill", field_id)
        return None

    async def _locate(self, field_id: str, step: PageStep) -> Locator:
        """The one node carrying this id; zero or several is a typed, value-free error (never ``.first``)."""
        self._check_destination(step)
        matches = await _guard(self.page.locator(f'[data-ja-id="{field_id}"]').all(), step, field_id)
        self._check_destination(step)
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
        self._check_destination("fill")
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
        self._check_destination("upload")
        await _guard(target.set_input_files(path), "upload", field_id)
        await _settle(self.page, "upload")

    async def advance(self) -> None:
        raw = await self._read_dom(_SNAPSHOT)
        if detect_challenge(_signals(raw)) or _is_final(raw):
            raise PageError("field_missing", "click")
        candidates = self.page.locator(_NEXT_CONTROL).and_(self.page.get_by_role("button", name=_NEXT))
        visible, _ = await _visible_all(candidates, "click")
        if len(visible) != 1:
            raise PageError("field_ambiguous" if visible else "field_missing", "click")
        self._check_destination("click")
        await _guard(visible[0].click(), "click")
        await _settle(self.page, "click")

    async def arm_confirmation(self) -> None:
        """Remember the page before the owner clicks Submit, for ``submitted`` to compare."""
        self._before_submit = (self.page.url, await self._done_lines())

    async def _done_lines(self) -> frozenset[str]:
        body = await _guard(self.page.inner_text("body"), "snapshot")
        return frozenset(_norm(line) for line in body.splitlines() if _DONE.search(line))

    async def submitted(self) -> bool:
        """A confirmation URL or confirmation text that was not there before the click; never a bare "thank you"."""
        deadline = asyncio.get_running_loop().time() + _CONFIRM_TIMEOUT_S
        while True:
            try:
                lines = await self._done_lines()  # a closed page is an error, not "no"
            except PageError as exc:
                if exc.code != "browser_timeout":
                    raise
                lines = frozenset()
            if self._before_submit is not None:
                url, seen = self._before_submit
                moved = self.page.url != url and _DONE_URL.search(urlsplit(self.page.url).path)
                if moved or lines - seen:
                    return True
            if self._before_submit is None or asyncio.get_running_loop().time() >= deadline:
                return False
            await asyncio.sleep(min(0.2, _CONFIRM_TIMEOUT_S))

    async def captcha_status(self) -> Literal["success", "unclear"]:
        """Success only when no challenge signal remains on the live page; anything else stays paused."""
        signals = _signals(await self._read_dom(_CHALLENGE_SIGNALS))
        return "unclear" if detect_challenge(signals) else "success"

    async def wait_settle(self, timeout_ms: int = 4000) -> None:
        await _settle(self.page, "navigate", timeout_ms=min(max(1, timeout_ms), 4000))
