"""Windowed Chrome behind ``PagePort`` for Greenhouse's own forms. Only ``submit`` clicks Submit."""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import parse_qs, urlsplit

from patchright.async_api import Error as BrowserError
from patchright.async_api import Locator, Page, Response
from patchright.async_api import TimeoutError as BrowserTimeoutError
from patchright.async_api import async_playwright as start_runtime

from job_automation.forms.domain.page import FormField, PageSnapshot, detect_challenge
from job_automation.forms.domain.rules import match_option
from job_automation.forms.ports import PageError, PageErrorCode, PageStep
from job_automation.jobs.domain.policies import normalize_label

_GREENHOUSE_HOST = re.compile(r"(?:job-)?boards(?:\.eu)?\.greenhouse\.io")
_GREENHOUSE_JOB_PATH = re.compile(r"/[A-Za-z0-9_-]+/jobs/[0-9]+")
_GREENHOUSE_EMBED = re.compile(r"[A-Za-z0-9_-]+/[0-9]+")  # board/posting of the embed form
_MAX_TEXT = 600
_MAX_OPTIONS = 500
# What a react-select shows as chosen, never the text typed into its open input.
_SHOWN = """e => {
  if (e.getAttribute('aria-expanded') === 'true') return '';
  for (let box = e.parentElement, depth = 0; box && depth < 4; box = box.parentElement, depth++) {
    if (box.querySelectorAll('[role=combobox]').length > 1) break;
    const text = box.querySelector('[class*="single-value" i]')?.textContent.replace(/\\s+/g, ' ').trim();
    if (text) return text;
  }
  return '';
}"""
_SNAPSHOT = """() => {
  const comboShown = __SHOWN__;
  const clean = s => (s || '').replace(/[\\x00-\\x20\\x7f\\s]+/g, ' ').trim().slice(0, __MAX_TEXT__);
  const shown = el => {
    const box = el.getBoundingClientRect();
    return box.width > 0 && box.height > 0 && getComputedStyle(el).visibility === 'visible';
  };
  const named = el => clean((el.getAttribute('aria-labelledby') || '').split(/\\s+/)
    .map(id => document.getElementById(id)?.textContent || '').join(' '));
  const ownLabel = el => {
    // An upload's own label is its button ("Attach"); the field's name is on the group around it.
    const group = el.type === 'file' && el.closest('[role=group][aria-labelledby]');
    const tag = (el.id && document.querySelector(`label[for="${CSS.escape(el.id)}"]`)) || el.closest('label');
    return named(el) || (group && named(group))
      || clean(tag?.innerText || el.getAttribute('aria-label') || el.placeholder || el.name);
  };
  let seq = Math.max(window.__jaSeq || 0,
    ...[...document.querySelectorAll('[data-ja-id]')].map(e => Number(e.dataset.jaId.slice(1)) || 0));
  const seen = new Set();
  const inputs = [...document.querySelectorAll('input,select,textarea')].filter(el =>
    !['hidden', 'submit', 'button', 'password'].includes(el.type) && (el.type === 'file' || shown(el)));
  const fields = inputs.map(el => {
    if (!el.dataset.jaId || seen.has(el.dataset.jaId)) el.dataset.jaId = 'f' + (++seq);
    seen.add(el.dataset.jaId);
    const box = el.type === 'checkbox' || el.type === 'radio';
    // Boxes sharing a name (or a list's "q[]") are one question; a radio's own label is just one answer.
    const many = el.type === 'checkbox' && el.name && (el.name.endsWith('[]')
      || document.querySelectorAll(`input[type=checkbox][name="${CSS.escape(el.name)}"]`).length > 1);
    const group = (el.type === 'radio' || many) && el.closest('fieldset,[role=radiogroup],[role=group]');
    const question = group ? named(group) || clean(
      group.querySelector(':scope > legend')?.innerText || group.getAttribute('aria-label')) : '';
    const own = ownLabel(el);
    const combo = el.getAttribute('role') === 'combobox';
    return {
      id: el.dataset.jaId,
      kind: combo ? 'combobox' : el.type === 'file' ? 'file' : box ? 'checkbox'
        : el.tagName === 'SELECT' ? 'select' : el.tagName === 'TEXTAREA' ? 'textarea' : 'text',
      group: el.type === 'radio' || many ? el.name || '' : '',
      visible: shown(el),
      label: question && question !== own ? clean(question.slice(0, 450) + ' — ' + own) : own,
      required: el.required || el.getAttribute('aria-required') === 'true',
      options: el.tagName === 'SELECT' ? [...el.options].map(o => o.text.trim()).filter(t => t) : [],
      value: box ? String(el.checked) : el.type === 'file' ? el.files[0]?.name || ''
        : el.tagName === 'SELECT' ? (el.value ? el.selectedOptions[0].text.trim() : '')
        : combo ? comboShown(el) : el.value,
      error: el.getAttribute('aria-invalid') === 'true',
    };
  });
  window.__jaSeq = seq;
  return {
    fields,
    markers: [...document.querySelectorAll('[id],[class]')].filter(shown)
      .flatMap(e => [e.id, ...e.classList]).filter(t => /captcha|challenge|turnstile|cf-/i.test(t)),
    frames: [...document.querySelectorAll('iframe')].filter(shown).map(f => f.src),
    auth: [...document.querySelectorAll('input[type=password],input[autocomplete=one-time-code]')].some(shown),
  };
}""".replace("__MAX_TEXT__", str(_MAX_TEXT)).replace("__SHOWN__", _SHOWN)
_PROBE_TIMEOUT_MS = 1500
_SELECT_TIMEOUT_MS = 3000
_PLACE_TIMEOUT_MS = 6000  # a geocoder answers slower than a fixed list
_DONE = re.compile(r"thank you|application (was |has been )?(received|submitted|sent)", re.IGNORECASE)
_SUBMIT = re.compile(r"^\s*submit(?: (?:my |your )?application)?\s*$", re.IGNORECASE)
_DONE_URL = re.compile(r"confirm|thank", re.IGNORECASE)

T = TypeVar("T")


def _same_place(wanted: str, offered: list[str]) -> int | None:
    """The one suggestion for this city in this country; none or several leaves it open."""
    city, *_, country = [normalize_label(part) for part in wanted.split(",")]
    hits = [i for i, text in enumerate(offered) if text.startswith(f"{city},") and text.endswith(country)]
    return hits[0] if len(hits) == 1 else None


def _shows_choice(shown: str, chosen: str) -> bool:
    """The display is the chosen label, or a letter-free part of it ("+1" for "Canada +1")."""
    return shown == chosen or (bool(re.fullmatch(r"[^a-z]+", shown)) and f" {shown} " in f" {chosen} ")


def _greenhouse_destination(url: str) -> tuple[str, str] | None:
    """Which posting an address is, or None when it is not Greenhouse's own page of one."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme != "https" or not _GREENHOUSE_HOST.fullmatch(parts.netloc):
        return None
    host = re.sub(r"^boards", "job-boards", parts.netloc)  # the old address leads to the new one
    if host == "job-boards.greenhouse.io" and parts.path == "/embed/job_app":
        query = parse_qs(parts.query)  # the board and posting live in the query here
        board, token = query.get("for", []), query.get("token", [])
        if len(board) != 1 or len(token) != 1 or not _GREENHOUSE_EMBED.fullmatch(f"{board[0]}/{token[0]}"):
            return None
        return host, f"{parts.path}?for={board[0]}&token={token[0]}"
    return (host, parts.path) if _GREENHOUSE_JOB_PATH.fullmatch(parts.path) else None


async def _guard(call: Awaitable[T], step: PageStep, field_id: str | None = None) -> T:
    """Await a browser call. Vendor text may echo a typed value, so no message, context or cause is kept."""
    code: PageErrorCode = "browser_error"
    try:
        return await call
    except BrowserTimeoutError:
        code = "browser_timeout"
    except BrowserError as exc:
        if "closed" in str(exc).casefold():
            code = "target_closed"
    raise PageError(code, step, field_id)


class ChromePage:
    def __init__(self, page: Page, *, expected_greenhouse_url: str | None = None) -> None:
        self.page = page
        self._expected = _greenhouse_destination(expected_greenhouse_url) if expected_greenhouse_url else None
        self._rejected_navigation = False
        self._before_submit: tuple[str, frozenset[str]] | None = None
        self._offered: dict[str, tuple[str, ...]] = {}  # each dropdown is opened once to read its options
        self._picked: dict[str, tuple[str, str]] = {}  # the value asked for and what the dropdown then showed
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

    @classmethod
    async def launch(cls, url: str, profile: Path, visible: bool) -> tuple[ChromePage, Any]:
        """Chrome with a private profile. Only one with a window can be taken over by the human."""
        if _greenhouse_destination(url) is None:
            raise PageError("unexpected_destination", "navigate")
        runtime = await start_runtime().start()
        context = None
        try:
            context = await runtime.chromium.launch_persistent_context(
                str(profile), channel="chrome", headless=not visible, no_viewport=True
            )
            page = context.pages[0] if context.pages else await context.new_page()
            adapter = cls(page, expected_greenhouse_url=url)
            response = await _guard(page.goto(url, wait_until="domcontentloaded", timeout=30_000), "navigate")
            adapter._check_destination("navigate")
            if response is None or not 200 <= response.status < 300:
                raise PageError("navigation_rejected", "navigate")
        except BaseException:
            if context is not None:
                await context.close()
            await runtime.stop()
            raise
        return adapter, runtime

    async def snapshot(self) -> PageSnapshot:
        self._check_destination("snapshot")
        raw: dict[str, Any] = await _guard(self.page.evaluate(_SNAPSHOT), "snapshot")
        self._check_destination("snapshot")
        frames, markers = tuple(raw["frames"]), tuple(raw["markers"])
        # While a CAPTCHA shows, fields are read but nothing on the page is clicked.
        probe = not detect_challenge(PageSnapshot(frames=frames, markers=markers))
        fields = []
        for row in raw["fields"]:
            if row["kind"] == "combobox":
                field_id = row["id"]
                known = self._offered.get(field_id, ())  # read before the check appeared
                options = (await self._options(field_id) if probe else known) if row["visible"] else ()
                value, shown = self._picked.get(field_id, ("", ""))
                if shown and shown == row["value"]:  # a compact display ("+1") reads back as the pick
                    row["value"] = value
                row |= {"kind": "select" if options else "text", "options": options}
            fields.append(FormField(**{**row, "options": tuple(row["options"])}))
        return PageSnapshot(
            fields=tuple(fields), frames=frames, markers=markers,
            auth=raw["auth"],
        )  # fmt: skip

    async def _options(self, field_id: str) -> tuple[str, ...]:
        """Open the dropdown, read it, always Escape. A failure or an endless list means no options."""
        if field_id not in self._offered:
            try:
                target = await self._locate(field_id, "snapshot")
                await target.click(timeout=_PROBE_TIMEOUT_MS)
                texts = await self._read_options(target, field_id, _PROBE_TIMEOUT_MS)
            except (BrowserError, PageError):
                texts = []
            await self._escape()
            self._offered[field_id] = tuple(filter(None, texts)) if len(texts) <= _MAX_OPTIONS else ()
        return self._offered[field_id]

    async def _escape(self) -> None:
        try:
            self._check_destination("snapshot")
            await self.page.keyboard.press("Escape")
        except BrowserError:
            return

    async def _listbox(self, target: Locator, field_id: str) -> Locator:
        scope = await _guard(target.evaluate("e => e.getAttribute('aria-controls') || ''"), "fill", field_id)
        return self.page.locator(f"[id={json.dumps(scope)}] [role=option]" if scope else "[role=option]")

    async def _read_options(self, target: Locator, field_id: str, timeout: int) -> list[str]:
        """The option texts once the list appears; none appearing in time gives ``[]``."""
        options = await self._listbox(target, field_id)
        try:
            await options.first.wait_for(timeout=timeout)
            texts = await options.all_text_contents()
        except BrowserError:
            return []
        return [" ".join(text.split())[:_MAX_TEXT] for text in texts]

    async def _type_and_read(self, target: Locator, field_id: str, typed: str, timeout: int) -> list[str]:
        self._check_destination("fill")
        await _guard(target.fill(typed), "fill", field_id)
        return await self._read_options(target, field_id, timeout)

    async def _select_combobox(self, target: Locator, field_id: str, value: str) -> None:
        """Choose the matching option and check it stuck; else leave the box empty."""
        shown = await _guard(target.evaluate(_SHOWN), "fill", field_id)
        if normalize_label(shown) == normalize_label(value):
            self._picked[field_id] = (value, shown)
            return
        self._picked.pop(field_id, None)
        failure = await self._pick(target, field_id, value)
        if failure is not None:
            self._check_destination("fill")
            await _guard(target.fill(""), "fill", field_id)
            await self._escape()
            raise PageError(failure, "fill", field_id)

    async def _pick(self, target: Locator, field_id: str, value: str) -> PageErrorCode | None:
        self._check_destination("fill")
        await _guard(target.click(timeout=_SELECT_TIMEOUT_MS), "fill", field_id)
        texts = await self._type_and_read(target, field_id, value, _SELECT_TIMEOUT_MS)
        found = match_option(value, texts)
        hit = texts.index(found) if found else None
        if hit is None and "," in value:  # a place box: it suggests for the city name only
            texts = await self._type_and_read(target, field_id, value.split(",")[0].strip(), _PLACE_TIMEOUT_MS)
            hit = _same_place(value, [normalize_label(text) for text in texts])
        if hit is None:
            return "option_not_found"
        options = await self._listbox(target, field_id)
        self._check_destination("fill")
        await _guard(options.nth(hit).click(timeout=_SELECT_TIMEOUT_MS), "fill", field_id)
        shown = await _guard(target.evaluate(_SHOWN), "fill", field_id)
        if not _shows_choice(normalize_label(shown), normalize_label(texts[hit])):
            return "option_not_selected"
        self._picked[field_id] = (value, shown)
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
                "e => /^(checkbox|radio)$/.test(e.type) ? 'checkbox'"
                " : e.getAttribute('role') === 'combobox' ? 'combobox' : e.tagName.toLowerCase()"
            ),
            "fill", field_id,
        )  # fmt: skip
        self._check_destination("fill")
        if kind == "combobox":
            await self._select_combobox(target, field_id, value)
        elif kind == "checkbox":
            await _guard(target.set_checked(value == "true"), "fill", field_id)
        elif kind == "select":
            offered = await _guard(target.evaluate("e => [...e.options].map(o => o.text.trim())"), "fill", field_id)
            if value not in offered:
                raise PageError("option_not_found", "fill", field_id)
            await _guard(target.select_option(label=value), "fill", field_id)
        else:
            await _guard(target.fill(value), "fill", field_id)

    async def upload(self, field_id: str, path: str) -> None:
        target = await self._locate(field_id, "upload")
        self._check_destination("upload")
        await _guard(target.set_input_files(path), "upload", field_id)

    async def arm_confirmation(self) -> None:
        """Remember the page before the owner clicks Submit, for ``submitted`` to compare."""
        self._before_submit = (self.page.url, await self._done_lines())

    async def _done_lines(self) -> frozenset[str]:
        body = await _guard(self.page.inner_text("body"), "snapshot")
        return frozenset(normalize_label(line) for line in body.splitlines() if _DONE.search(line))

    async def submit(self) -> None:
        """Click the one Submit button of the form; none or several is an error."""
        self._check_destination("submit")
        buttons = self.page.get_by_role("button", name=_SUBMIT)
        count = await _guard(buttons.count(), "submit")
        if count != 1:
            raise PageError("field_ambiguous" if count else "field_missing", "submit")
        await _guard(buttons.click(timeout=_SELECT_TIMEOUT_MS), "submit")

    async def submitted(self) -> bool:
        """Whether a confirmation shows that was not there before the click. A closed page is an error, not "no"."""
        if self._before_submit is None:
            return False
        url, seen = self._before_submit
        new = await self._done_lines() - seen
        return bool(new) or (self.page.url != url and _DONE_URL.search(urlsplit(self.page.url).path) is not None)
