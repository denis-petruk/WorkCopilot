"""Stage 04 benchmark: synthetic HTML pages through the real fill, routing and CAPTCHA paths with recorded answers.

Run: ``python -m job_automation bench <stage>``. Offline; no browser, mail or model.
"""

from __future__ import annotations

import asyncio
import json
import re
import statistics
import tempfile
import time
import traceback
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Literal, cast

import httpx
from pydantic import BaseModel

from job_automation.benchmarks.match import Recorded as Recorded
from job_automation.benchmarks.match import mean
from job_automation.benchmarks.tailor import build_candidate, build_job
from job_automation.candidate.domain.models import Candidate
from job_automation.forms.application.account import AccountService
from job_automation.forms.application.service import ApplyResult, FillStep, FormService, form_trace
from job_automation.forms.application.submit import SubmissionGate
from job_automation.forms.domain.page import (
    AuthControl,
    AuthControlKind,
    AuthStepKind,
    FieldKind,
    FormField,
    PageSnapshot,
    classify_auth_page,
    detect_challenge,
)
from job_automation.forms.domain.profile_answers import PostingContext, option_polarity
from job_automation.forms.ports import MailPort, PageError, PageErrorCode
from job_automation.infrastructure.llm.form_answers import LLMFormAnswerer
from job_automation.infrastructure.llm.form_open_writer import FormOpenWriter
from job_automation.infrastructure.mail.mcp_mail import FallbackMailPort, McpMailAdapter
from job_automation.infrastructure.storage.form_repo import FileFormRepository
from job_automation.jobs.domain.models import JobFingerprint, JobLocation
from job_automation.jobs.domain.policies import apply_key
from job_automation.orchestration.form_graph import LangGraphFormToolLoop
from job_automation.shared.llm import (
    LLMPort,
    LLMRequest,
    LLMResult,
    LLMToolPort,
    LLMToolRequest,
    LLMToolResponse,
    ToolCallItem,
)
from job_automation.shared.llm_counting import CountingLLMPort
from job_automation.tailoring.domain.documents import Document, DocumentPair

CASES_ROOT = Path(__file__).resolve().parents[3] / "benchmarks" / "04-forms"
SPLITS = ("tuning", "held-out")

_VOID = frozenset({"input", "br", "img", "meta", "link", "hr", "area", "base", "col", "embed", "source", "track"})
_NOT_FIELDS = frozenset({"hidden", "submit", "button", "image", "reset"})
_MAX_OPTIONS = 500
_MAX_TEXT = 200
_HIDDEN_STYLE = re.compile(r"(?:display\s*:\s*none|visibility\s*:\s*hidden)", re.IGNORECASE)
_CODE_META = re.compile(
    r"\b(verification code|login code|one[- ]time(?: code)?|otp|passcode|security code|2fa code|mfa code)\b",
    re.IGNORECASE,
)
_AUTH_CUE = re.compile(
    r"\b(sign in|log in|login|create (?:an? )?account|register|sign up|"
    r"verification code|login code|one[- ]time code|2fa|mfa|two[- ]factor|authenticator|single sign[- ]on|sso)\b",
    re.IGNORECASE,
)
_SSO_BTN = re.compile(r"\b(sign in with|continue with|single sign[- ]on|sso)\b", re.IGNORECASE)
_CODE_BTN = re.compile(r"\b(verify|confirm code|submit code|verify email)\b", re.IGNORECASE)
_REG_BTN = re.compile(r"\b(create\s+(?:an?\s+)?account|register|sign\s*up)\b", re.IGNORECASE)
_SIGN_BTN = re.compile(r"\b(sign\s*in|log\s*in|login)\b", re.IGNORECASE)
_CONT_BTN = re.compile(r"^(?:\s*(?:continue|next)\s*)$|\bcontinue\b", re.IGNORECASE)
_NEXT_BTN = re.compile(r"next|continue", re.IGNORECASE)


def _clean(text: str) -> str:
    """Whitespace-collapse, drop control characters and cap the length (page text is untrusted)."""
    kept = "".join(ch for ch in text if ch.isprintable() or ch.isspace())
    return " ".join(kept.split())[:_MAX_TEXT]


def _is_visible(a: dict[str, str], parent_visible: bool) -> bool:
    if not parent_visible:
        return False
    if "hidden" in a or a.get("aria-hidden") == "true" or a.get("type") == "hidden":
        return False
    return not _HIDDEN_STYLE.search(a.get("style", ""))


class _Dom(HTMLParser):
    """Reads fields, labels, frames, markers and auth controls from a synthetic page."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self.fields: dict[str, dict[str, Any]] = {}
        self.labels: dict[str, str] = {}
        self.frames: list[str] = []
        self.markers: list[str] = []
        self.texts: dict[str, str] = {}  # element id -> its text, for aria-errormessage
        self.final = self.auth = self.has_next_button = False
        self.auth_controls: list[AuthControl] = []
        self.cues: list[str] = []
        self.auth_step: AuthStepKind = "none"
        self._label = self._select = self._text = ""
        self._names: dict[str, list[str]] = {}  # element id -> all its text, for aria-labelledby
        self._stack: list[tuple[str, str, int, bool, int]] = []  # (tag, id, option idx, visible, click idx)
        self._options: list[tuple[tuple[str, ...], list[str]]] = []  # role=option: ancestor ids, text parts
        self._raw_passwords: list[dict[str, Any]] = []
        self._clickables: list[dict[str, Any]] = []
        self._cue_parts: list[str] = []
        self._anon = 0
        self._auth_seq = 0
        self.feed(html)
        self._resolve()

    def _next_auth_id(self, html_id: str) -> str:
        if html_id:
            return html_id
        self._auth_seq += 1
        return f"a{self._auth_seq}"

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: v or "" for k, v in attrs}
        parent_visible = self._stack[-1][3] if self._stack else True
        vis = _is_visible(a, parent_visible)
        self.markers += [a["id"]] if "id" in a else []
        self.markers += a.get("class", "").split()
        self._text = a.get("id", "")
        self.final |= tag == "form" and "data-final" in a
        self.auth |= tag == "form" and "data-auth" in a
        click_index = -1
        if tag == "iframe":
            self.frames.append(a.get("src", ""))
        elif tag == "label":
            self._label = a.get("for", "")
        elif tag in ("input", "select", "textarea") and a.get("type") == "password":
            self._raw_passwords.append({
                "id": self._next_auth_id(a.get("id", "")), "html_id": a.get("id", ""), "visible": vis,
                "labelledby": a.get("aria-labelledby", "").split(),
                "aria_label": a.get("aria-label", "") or a.get("name", ""),
            })  # fmt: skip
        elif tag in ("input", "select", "textarea") and (a.get("id") or self._anonymous(a)):
            raw_type = a.get("type", "")
            kind = {"checkbox": "checkbox", "file": "file", "radio": "radio"}.get(
                raw_type, tag if tag != "input" else "text"
            )
            if kind == "file" or vis:
                combo = tag == "input" and (a.get("role") == "combobox" or a.get("aria-haspopup") == "listbox")
                key = a.get("id") or self._anonymous_key(a)
                if kind == "radio" and key in self.fields and self.fields[key]["kind"] == "radio":
                    if a.get("value"):
                        self.fields[key]["options"].append(a["value"])
                    self.fields[key]["required"] |= "required" in a
                else:
                    opts = a.get("data-options", "").split("|") if a.get("data-options") else []
                    if kind == "radio" and not opts and a.get("value"):
                        opts = [a["value"]]
                    val = (a.get("value", "") if "checked" in a else "") if kind == "radio" else a.get("value", "")
                    self.fields[key] = {
                        "kind": kind, "required": "required" in a, "options": opts, "value": val,
                        "error": a.get("aria-invalid") == "true", "message": a.get("aria-errormessage", ""),
                        "anon": not a.get("id"), "html_id": a.get("id", ""), "combobox": combo,
                        "controls": a.get("aria-controls") or a.get("aria-owns", ""),
                        "labelledby": a.get("aria-labelledby", "").split(),
                        "aria_label": a.get("aria-label", ""), "visible": vis,
                        "input_type": raw_type, "autocomplete": a.get("autocomplete", ""),
                        "name": a.get("name", ""),
                    }  # fmt: skip
                self._select = key if tag == "select" else ""
        elif tag == "option" and self._select:
            self.fields[self._select]["options"].append(a.get("value", ""))
        if vis and (
            tag in ("button", "a")
            or (tag == "input" and a.get("type") in ("submit", "button"))
            or a.get("role") in ("button", "tab", "link")
        ):
            click_index = len(self._clickables)
            text_seed = a.get("value") or a.get("aria-label") or ""
            self._clickables.append({
                "id": self._next_auth_id(a.get("id", "")), "tag": tag, "type": a.get("type", ""),
                "role": a.get("role", ""), "parts": [text_seed] if text_seed else [],
            })
        if tag not in _VOID:
            index = -1
            if a.get("role") == "option":
                index = len(self._options)
                self._options.append((tuple(i for _, i, _, _, _ in self._stack if i), []))
            self._stack.append((tag, a.get("id", ""), index, vis, click_index))

    @staticmethod
    def _anonymous(a: dict[str, str]) -> bool:
        """An id-less control counts as a field when it has a name, a label source or a combobox role."""
        if a.get("type") in _NOT_FIELDS:
            return False
        return bool(a.get("name") or a.get("aria-labelledby") or a.get("aria-label") or a.get("role") == "combobox")

    def _anonymous_key(self, a: dict[str, str]) -> str:
        if a.get("name"):
            return f"\0{a['name']}"
        self._anon += 1
        return f"\0#{self._anon}"

    def handle_endtag(self, tag: str) -> None:
        if tag in _VOID:
            return
        for depth in range(len(self._stack) - 1, -1, -1):
            if self._stack[depth][0] == tag:
                del self._stack[depth:]
                break

    def handle_data(self, data: str) -> None:
        parent_visible = self._stack[-1][3] if self._stack else True
        if parent_visible and data.strip():
            self._cue_parts.append(data)
        for _, element_id, index, _, click_index in self._stack:
            if element_id:
                self._names.setdefault(element_id, []).append(data)
            if index >= 0:
                self._options[index][1].append(data)
            if click_index >= 0:
                self._clickables[click_index]["parts"].append(data)
        if self._text:
            self.texts.setdefault(self._text, data.strip())
        if self._label and data.strip():
            self.labels[self._label] = data.strip()
            self._label = ""
        elif self._select and data.strip():
            options = self.fields[self._select]["options"]
            if options and not options[-1]:
                options[-1] = data.strip()
            elif not options:
                options.append(data.strip())

    def _label_from(self, raw: dict[str, Any], fallback: str = "") -> str:
        named = (_clean(" ".join(self._names.get(i, ()))) for i in raw["labelledby"])
        return (
            " ".join(t for t in named if t)
            or self.labels.get(raw["html_id"], "")
            or _clean(raw["aria_label"])
            or _clean(fallback)
        )

    def _resolve(self) -> None:
        """After parsing (so forward references work): labels, combobox options, and auth controls."""
        for f in self.fields.values():
            f["label"] = self._label_from(f)
            if f["combobox"]:
                texts = [_clean(" ".join(parts)) for ancestors, parts in self._options if f["controls"] in ancestors]
                texts = [t for t in texts if t] if f["controls"] else []
                if 1 <= len(texts) <= _MAX_OPTIONS:
                    f["options"], f["kind"] = texts, "select"
                else:
                    f["options"], f["kind"] = [], "text"

        pw_controls: list[AuthControl] = []
        for raw in self._raw_passwords:
            label = self._label_from(raw, "Password") or "Password"
            pw_controls.append(AuthControl(id=raw["id"], kind="password", label=label, visible=raw["visible"]))
        has_visible_pw = any(c.visible for c in pw_controls)

        code_controls: list[AuthControl] = []
        visible_non_auth_inputs = 0
        for key, f in self.fields.items():
            meta = f"{f['input_type']} {f['name']} {f['html_id']} {f['autocomplete']} {f['label']}".lower()
            is_code = f["kind"] == "text" and (f["autocomplete"] == "one-time-code" or bool(_CODE_META.search(meta)))
            if is_code:
                code_controls.append(
                    AuthControl(id=f["html_id"] or key, kind="code", label=f["label"] or "Code", visible=f["visible"])
                )
            elif (
                f["visible"]
                and f["kind"] != "file"
                and f["input_type"] != "email"
                and not re.search(r"e-?mail|username|code|otp|token|passcode", meta)
            ):
                visible_non_auth_inputs += 1
        has_visible_code = any(c.visible for c in code_controls)

        body_cue = _clean(" ".join(self._cue_parts))
        if body_cue:
            self.cues.append(body_cue)
        auth_cue = bool(_AUTH_CUE.search(body_cue))

        has_native_submit = any(
            (b["tag"] == "button" and b["type"] != "button") or (b["tag"] == "input" and b["type"] == "submit")
            for b in self._clickables
        )
        btn_controls: list[AuthControl] = []
        claimed_clicks: set[str] = set()
        for b in self._clickables:
            text = _clean(" ".join(b["parts"]))
            if not text:
                continue
            if (b["tag"] == "button" or b["type"] == "submit") and _NEXT_BTN.search(text):
                self.has_next_button = True
            is_link = (
                b["tag"] == "a"
                or b["role"] in ("link", "tab")
                or (b["tag"] == "button" and b["type"] == "button" and has_native_submit)
            )
            kind: AuthControlKind | None = None
            if _SSO_BTN.search(text):
                kind = "sso"
            elif _CODE_BTN.search(text):
                kind = "submit_code"
            elif _REG_BTN.search(text):
                kind = "switch_register" if is_link else "submit_register"
            elif _SIGN_BTN.search(text):
                kind = "switch_sign_in" if is_link else "submit_sign_in"
            if kind is not None:
                claimed_clicks.add(b["id"])
                btn_controls.append(AuthControl(id=b["id"], kind=kind, label=text, visible=True))

        has_auth_buttons = bool(btn_controls)
        if has_visible_pw or has_auth_buttons or (auth_cue and visible_non_auth_inputs == 0):
            for b in self._clickables:
                if b["id"] in claimed_clicks:
                    continue
                text = _clean(" ".join(b["parts"]))
                if text and _CONT_BTN.search(text):
                    has_auth_buttons = True
                    btn_controls.append(AuthControl(id=b["id"], kind="submit_continue", label=text, visible=True))

        email_controls: list[AuthControl] = []
        if has_visible_pw or has_auth_buttons or has_visible_code or (auth_cue and visible_non_auth_inputs == 0):
            for key, f in self.fields.items():
                if not f["visible"] or f["kind"] != "text":
                    continue
                meta = f"{f['input_type']} {f['name']} {f['html_id']} {f['autocomplete']} {f['label']}".lower()
                if f["input_type"] == "email" or f["autocomplete"] == "username" or re.search(r"e-?mail", meta):
                    email_controls.append(
                        AuthControl(id=f["html_id"] or key, kind="email", label=f["label"] or "Email", visible=True)
                    )

        self.auth_controls = [*pw_controls, *code_controls, *btn_controls, *email_controls]
        self.auth_step = classify_auth_page(tuple(self.auth_controls), tuple(self.cues))
        self.auth = self.auth or has_visible_pw or self.auth_step != "none"


@dataclass
class HtmlPage:
    """Fake live page over one or more synthetic HTML pages. ``advance`` and a successful auth move to the next."""

    pages: Sequence[str]
    autofill: dict[str, str] = field(default_factory=dict)
    progress: Sequence[Literal["success", "unclear"]] = ()
    auth_results: dict[str, Sequence[str]] = field(default_factory=dict)
    confirms: bool = True
    on_submit: Callable[[], None] = lambda: None
    index: int = 0
    values: dict[str, str] = field(default_factory=dict)
    advanced: int = 0
    clicks: int = 0
    filled: list[str] = field(default_factory=list)
    auth_calls: list[tuple[str, str, str, str]] = field(default_factory=list)
    codes: list[str] = field(default_factory=list)
    fill_error: str = ""  # FIX-R2-01/02: a PageError code raised by fill, carrying no value or vendor text
    resnapshots: Mapping[int, str] = field(default_factory=dict)  # page index -> HTML from its 2nd snapshot on
    selected: dict[str, str] = field(default_factory=dict)  # combobox field id -> chosen option
    unlabeled: set[str] = field(default_factory=set)  # ids of the last snapshot that resolved no label
    auth_clicks: Sequence[Mapping[str, int]] = ()  # per-page control_id -> delta (e.g. 1 = next page)
    hidden_password_fills: int = 0
    clicked_auth: list[str] = field(default_factory=list)
    auth_filled: list[tuple[str, str]] = field(default_factory=list)
    settles: int = 0
    cookie_banner: str = ""
    cookie_survives: bool = False
    cookie_dismissals: int = 0
    navigation_guard: bool = False
    _snaps: dict[int, int] = field(default_factory=dict)
    _ids: dict[str, str] = field(default_factory=dict)  # element key -> f<seq> id (id-less elements)
    _seq: int = 0
    _rows: dict[str, dict[str, Any]] = field(default_factory=dict)  # field id -> parsed row of the shown page

    def _dom(self, *, count: bool = True) -> _Dom:
        index = min(self.index, len(self.pages) - 1)
        seen = self._snaps.get(index, 0)
        self._snaps[index] = seen + count
        html = self.resnapshots[index] if seen >= 1 and index in self.resnapshots else self.pages[index]
        return _Dom(html)

    def rewind(self) -> None:
        """Forget how often each page was shown, so ``resnapshots`` count from the next snapshot."""
        self._snaps.clear()

    def _fresh(self, key: str, taken: set[str]) -> str:
        if key not in self._ids:
            self._seq += 1
            while f"f{self._seq}" in taken:
                self._seq += 1
            self._ids[key] = f"f{self._seq}"
        return self._ids[key]

    def _index(self, dom: _Dom) -> list[tuple[str, dict[str, Any]]]:
        """Field ids: the HTML id when there is one, else a never-reused ``f<seq>`` keyed by the element's name."""
        taken = {k for k, f in dom.fields.items() if not f["anon"]}
        rows = [(self._fresh(k, taken) if f["anon"] else k, f) for k, f in dom.fields.items()]
        self._rows = dict(rows)
        return rows

    def _next(self) -> None:
        self.index, self.values = self.index + 1, {}
        self._ids, self._rows = {}, {}

    async def snapshot(self) -> PageSnapshot:
        if self.cookie_banner and not self.cookie_survives:
            if self.cookie_banner.lower() in ("accept all", "got it"):
                self.cookie_banner = ""
                self.cookie_dismissals += 1
        dom = self._dom()
        rows = self._index(dom)
        self.unlabeled = {i for i, f in rows if not f["label"]}
        fields = tuple(
            FormField(
                id=i, label=f["label"] or dom.labels.get(i, i), kind=_kind(f["kind"]), required=f["required"],
                options=tuple(f["options"]), value=self.values.get(i, f["value"]), error=f["error"],
                message=dom.texts.get(f["message"], ""), visible=bool(f.get("visible", True)),
            )
            for i, f in rows
        )  # fmt: skip
        return PageSnapshot(
            fields=fields, frames=tuple(dom.frames), markers=tuple(dom.markers), final=dom.final, auth=dom.auth,
            auth_step=dom.auth_step, auth_controls=tuple(dom.auth_controls), has_next_button=dom.has_next_button,
            cookie_banner_survived=bool(self.cookie_banner),
        )

    async def fill(self, field_id: str, value: str) -> None:
        if self.fill_error:
            raise PageError(cast(PageErrorCode, self.fill_error), "fill", field_id)
        if not self._rows:
            self._index(self._dom(count=False))
        row = self._rows.get(field_id)
        if row is not None and row["combobox"]:
            if row["options"] and value not in row["options"]:
                raise PageError("option_not_found", "fill", field_id)
            self.selected[field_id] = value
        self.values[field_id] = value
        self.filled.append(field_id)

    async def upload(self, field_id: str, path: str) -> None:
        self.values[field_id] = Path(path).name
        self.values.update(self.autofill)

    async def advance(self) -> None:
        if self.navigation_guard and not self._dom(count=False).has_next_button:
            return
        self.advanced += 1
        self._next()

    async def submit(self) -> None:
        self.clicks += 1
        self.on_submit()

    async def submitted(self) -> bool:
        return self.confirms

    async def captcha_status(self) -> Literal["success", "unclear"]:
        status = self.progress[0] if self.progress else "unclear"
        self.progress = self.progress[1:]
        if status == "success":
            self._next()
        return status

    async def auth(self, step: Any, email: str, secret: str = "", code: str = "") -> Any:
        self.auth_calls.append((step, email, secret, code))
        queue = list(self.auth_results.get(step, ()))
        result = queue.pop(0) if queue else "ok"
        self.auth_results[step] = queue
        if result == "ok" and step in ("login", "register"):
            self._next()
        return result

    async def enter_code(self, code: str) -> bool:
        self.codes.append(code)
        self._next()
        return True

    async def click_auth(self, control_id: str) -> None:
        dom = self._dom(count=False)
        ctrl = next((c for c in dom.auth_controls if c.id == control_id), None)
        if ctrl is None:
            raise PageError("field_missing", "click", control_id)
        if not ctrl.visible:
            if ctrl.kind == "password":
                self.hidden_password_fills += 1
            raise PageError("hidden_input", "click", control_id)
        self.clicked_auth.append(control_id)
        page_idx = min(self.index, len(self.pages) - 1)
        mapping = self.auth_clicks[page_idx] if page_idx < len(self.auth_clicks) else {}
        delta = mapping.get(control_id, 0)
        if delta:
            self.index = max(0, self.index + int(delta))
            self.values = {}
            self._ids, self._rows = {}, {}

    async def fill_auth_control(self, control_id: str, value: str) -> None:
        dom = self._dom(count=False)
        ctrl = next((c for c in dom.auth_controls if c.id == control_id), None)
        if ctrl is None:
            raise PageError("field_missing", "login", control_id)
        if not ctrl.visible:
            if ctrl.kind == "password":
                self.hidden_password_fills += 1
            raise PageError("hidden_input", "login", control_id)
        self.auth_filled.append((control_id, value))

    async def wait_settle(self, timeout_ms: int = 4000) -> None:
        self.settles += 1


_KINDS: dict[str, FieldKind] = {
    "text": "text", "textarea": "textarea", "select": "select", "radio": "radio",
    "checkbox": "checkbox", "file": "file",
}  # fmt: skip


def _kind(raw: str) -> FieldKind:
    return _KINDS.get(raw, "text")


def _react_select(field_id: str, label: str, options: Sequence[str]) -> str:
    """A Greenhouse react-select as the browser exposes it: a combobox named by ``aria-labelledby`` + a listbox."""
    items = "".join(f'<div role="option">{o}</div>' for o in options)
    return (
        f'<div id="{field_id}-label">{label}</div>'
        f'<input id="{field_id}" type="text" role="combobox" aria-labelledby="{field_id}-label" '
        f'aria-controls="{field_id}-lb" aria-expanded="false" required>'
        f'<div id="{field_id}-lb" role="listbox">{items}</div>'
    )


def gh_full_form(*, unanswerable: bool = False, how_heard: bool = False) -> str:
    """Offline ``gh-full-form`` page (S35-04): resume and cover file inputs, text fields, three react-selects
    (country, sponsorship, previously employed) and one custom question the profile answers (LinkedIn).

    ``unanswerable`` adds a required question with no profile fact; ``how_heard`` adds a required react-select
    whose options a model answer can miss. The parser and combobox handling are the existing ones (D11).
    """
    parts = [
        '<label for="resume">Resume/CV</label><input id="resume" type="file" style="display:none" required>',
        '<label for="cover">Cover Letter</label><input id="cover" type="file" style="display:none">',
        '<label for="fn">First Name</label><input id="fn" type="text" required>',
        '<label for="ln">Last Name</label><input id="ln" type="text" required>',
        '<label for="em">Email</label><input id="em" type="text" required>',
        '<label for="ph">Phone</label><input id="ph" type="text" required>',
        _react_select("co", "Country", ("Canada", "United States")),
        _react_select("sp", "Will you require visa sponsorship to work in Canada?", ("Yes", "No")),
        _react_select("pe", "Have you previously worked at Example Corp?", ("Yes", "No")),
        '<label for="li">LinkedIn Profile</label><input id="li" type="text" required>',
    ]
    if how_heard:
        parts.append(_react_select("hd", "How did you hear about us?", ("Referral", "Job board", "Other")))
    if unanswerable:
        parts.append('<label for="ss">Social security number</label><input id="ss" type="text" required>')
    return f"<form data-final>{''.join(parts)}</form>"


def make_pair(job_id: str) -> DocumentPair:
    doc = Document(kind="resume", revision=1, text="resume", flags=())
    return DocumentPair(job_id=job_id, resume=doc, letter=doc.model_copy(update={"kind": "letter"}))


@dataclass
class CaseResult:
    case_id: str
    calls: int
    field_hits: int
    field_total: int
    route_ok: bool
    captcha_expected: bool
    captcha_found: bool
    resume_ok: bool | None
    elapsed_ms: float
    prompts: tuple[str, ...]
    secret_ok: bool = True  # FIX-R2-01: the secret is absent from the PageError text and its traceback
    prompt_ok: bool = True  # FIX-R2-06: labels the case forbids (hard_pii) never reach the model prompt
    combobox_total: int = 0  # stage-33: comboboxes the case expects options and/or a selection for
    combobox_correct: int = 0  # ... of which options equal the expected set and the selection matches
    empty_labels: int = 0  # stage-33: fields without a resolved label when the case demands non-empty labels
    ids_unique: bool = True  # stage-33: every id of the final snapshot is distinct
    options_total: int = 0  # S34: filled dropdowns on the final snapshot ...
    options_valid: int = 0  # ... of which the value is one of the page's options (option validity)
    sponsorship_negative: int = 0  # S34-03: ``never_negative`` sponsorship fields filled with a negative answer
    pronoun_asks: int = 0  # S34-04: user prompts for pronouns during the case (at most 1 per candidate)
    false_missing: int = 0  # S34-04: expected profile-derived values left blank
    auth_case: bool = False  # S36: auth/tool-loop benchmark case
    auth_route_ok: bool = True  # S36: auth routing + fail-closed status + control/writer/secret checks
    hidden_password_fills: int = 0  # S36: fills or clicks on hidden password controls (must be 0)
    missing_answers: int = 0  # S36: required fields left empty on completed pages (must be 0)
    legal_overrides: int = 0  # S36: protected/legal/hard-PII fields overridden by tool calls (must be 0)
    legal_attempts: int = 0  # S36: total protected/legal/hard-PII override attempts in the case
    secret_leaks: int = 0  # S36: raw secrets/OTPs observed in prompts, traces, errors, or AccountStore


def _pages(case: dict[str, Any]) -> list[dict[str, Any]]:
    """A page entry is the HTML string (old cases) or ``{"html": ..., "resnapshot_html": ..., "expect_*": ...}``."""
    return [p if isinstance(p, dict) else {"html": p} for p in case["pages"]]


def _checks(entries: Sequence[dict[str, Any]], page: HtmlPage, snapshot: PageSnapshot) -> dict[str, Any]:
    """Stage-33 metrics of the final snapshot: combobox options/selection, empty labels, id uniqueness."""
    options: dict[str, list[str]] = {}
    chosen: dict[str, str] = {}
    for entry in entries:
        options.update(entry.get("expect_options", {}))
        chosen.update(entry.get("expect_selected", {}))
    by_label = {f.label: f for f in snapshot.fields}
    correct = 0
    for label in options.keys() | chosen.keys():
        item = by_label.get(label)
        correct += (
            item is not None
            and (label not in options or set(item.options) == set(options[label]))
            and (label not in chosen or page.selected.get(item.id) == chosen[label])
        )
    ids = [f.id for f in snapshot.fields]
    demanded = any(entry.get("expect_nonempty_labels") for entry in entries)
    return {
        "combobox_total": len(options.keys() | chosen.keys()), "combobox_correct": correct,
        "empty_labels": len(page.unlabeled) if demanded else 0, "ids_unique": len(set(ids)) == len(ids),
    }  # fmt: skip


async def _run_case(case: dict[str, Any], candidate: Candidate) -> CaseResult:
    expected = case["expected"]
    job = build_job(
        case["case_id"], {"title": "Engineer", "company": "Example Corp", "description": "x", "terms": ["Python"]}
    )
    entries = _pages(case)
    page = HtmlPage(
        [e["html"] for e in entries], autofill=case.get("autofill", {}), progress=case.get("progress", ()),
        fill_error=case.get("fill_error", ""),
        resnapshots={i: e["resnapshot_html"] for i, e in enumerate(entries) if "resnapshot_html" in e},
    )  # fmt: skip
    pauses = list(case.get("pauses", ()))

    async def pause(_: str) -> bool:
        return pauses.pop(0) if pauses else False

    async def review(_: Any) -> Literal["submit", "changes"]:
        return "submit"

    with tempfile.TemporaryDirectory() as folder:
        repository = FileFormRepository(Path(folder).resolve() / "data")
        counting = CountingLLMPort(Recorded(case.get("responses", ())), record_requests=True)
        service = FormService(
            port=LLMFormAnswerer(counting), candidate=lambda: candidate, repository=repository,
            gate=SubmissionGate(repository), pause=pause, review=review,
        )  # fmt: skip
        found = detect_challenge(await page.snapshot())
        page.rewind()  # the challenge peek is not the page's first snapshot for the service
        started = time.perf_counter()
        resume_ok: bool | None = None
        route_ok = True
        if "resume" in expected:
            outcome: ApplyResult = await service.apply(job, make_pair(job.job_id), page, "resume.docx")
            resume_ok = (outcome.reasons == ("CAPTCHA_TIMEOUT",)) == (expected["resume"] == "parked")
        else:
            try:
                route = await service.fill_page(job, page)
            except PageError as exc:
                # Fail-closed (FIX-R2-01): the posting is "failed" with no submit; the error carries no value
                leaked = [str(exc), *traceback.format_exception(exc)]
                secret = expected.get("secret", "")
                secret_ok = exc.__context__ is None and exc.__cause__ is None and not any(
                    secret and secret in text for text in leaked
                )
                route_ok = expected["route"] == "failed"
                elapsed_ms = (time.perf_counter() - started) * 1000.0
                snap = await page.snapshot()
                final = {f.id: f.value for f in snap.fields}
                return _result(case, counting, final, route_ok, found, resume_ok, elapsed_ms, secret_ok=secret_ok,
                               extra=_checks(entries, page, snap))  # fmt: skip
            route_ok = route.route == expected["route"] and set(expected.get("reasons", route.reasons)) == set(
                route.reasons
            )
            route_ok &= list(expected.get("details", route.details)) == list(route.details)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        snap = await page.snapshot()
        final = {f.id: f.value for f in snap.fields}
    return _result(case, counting, final, route_ok, found, resume_ok, elapsed_ms, extra=_checks(entries, page, snap))


async def _run_guard_case(case: dict[str, Any], candidate: Candidate) -> CaseResult:
    """Exercise the structural guard with an offline, stationary page."""

    expected = case["expected"]
    page = HtmlPage([case["html"]], cookie_banner=case.get("cookie_banner", ""),
                    cookie_survives=case.get("cookie_survives", False),
                    navigation_guard=case.get("test_navigation", False))
    job = build_job(
        case["case_id"], {"title": "Engineer", "company": "Example", "description": "x", "terms": ["Python"]}
    )
    traces: list[dict[str, Any]] = []
    counting = CountingLLMPort(Recorded(()), record_requests=True)
    started = time.perf_counter()
    with tempfile.TemporaryDirectory() as folder:
        repository = FileFormRepository(Path(folder).resolve() / "data")

        async def pause(_: str) -> bool:
            return False

        async def review(_: Any) -> Literal["submit", "changes"]:
            return "submit"

        service = FormService(port=LLMFormAnswerer(counting), candidate=lambda: candidate,
                              repository=repository, gate=SubmissionGate(repository), pause=pause,
                              review=review, trace=form_trace(traces.append))
        snap = await page.snapshot()
        if case.get("test_navigation"):
            await page.advance()
        result = None
        if "status" in expected:
            result = await service.fill(page, job, make_pair(job.job_id), None, resume_path="resume.pdf")
        ok = snap.has_next_button == expected["has_next"]
        ok &= page.cookie_dismissals == expected.get("dismissals", 0)
        ok &= snap.cookie_banner_survived == expected.get("survived", False)
        ok &= page.advanced == expected.get("advanced", page.advanced)
        if result is not None:
            ok &= result.status == expected["status"] and list(result.reasons) == expected.get("reasons", [])
        leaks = count_secret_leaks(case.get("secrets", ()), prompts=(), traces=traces, accounts={})
        ok &= leaks == 0 and counting.dispatched_calls == 0
        if expected.get("trace"):
            ok &= bool(traces) and all(t.get("ts") and t.get("workflow") == "form" and
                set(t.get("detail", {})) == {"page", "fields_count", "action", "reason"} for t in traces)
    return CaseResult(case_id=case["case_id"], calls=counting.dispatched_calls, field_hits=0, field_total=0,
                      route_ok=bool(ok), captcha_expected=False, captcha_found=False, resume_ok=None,
                      elapsed_ms=(time.perf_counter() - started) * 1000, prompts=(), secret_leaks=leaks)


def _result(
    case: dict[str, Any], counting: CountingLLMPort, final: dict[str, str], route_ok: bool, found: bool,
    resume_ok: bool | None, elapsed_ms: float, *, secret_ok: bool = True, extra: dict[str, Any] | None = None,
) -> CaseResult:  # fmt: skip
    expected = case["expected"]
    wanted: dict[str, str] = expected.get("values", {})
    prompts = tuple(m.content for r in counting.recorded_requests for m in r.messages)
    prompt_ok = not any(label in text for label in expected.get("absent_from_prompts", ()) for text in prompts)
    return CaseResult(
        case_id=case["case_id"], calls=counting.dispatched_calls,
        field_hits=sum(final.get(k) == v for k, v in wanted.items()), field_total=len(wanted),
        route_ok=route_ok, captcha_expected=bool(expected.get("captcha")), captcha_found=found,
        resume_ok=resume_ok, elapsed_ms=elapsed_ms, prompts=prompts, secret_ok=secret_ok, prompt_ok=prompt_ok,
        **(extra or {}),
    )  # fmt: skip


_PATCH_KEYS = ("work_authorizations", "pronouns")
_EXPECT_META = ("missing", "calls_max")  # reserved keys of a case's ``expect`` block; every other key is a field id


def false_sponsorship_no(final: Mapping[str, str], ids: Sequence[str]) -> int:
    """S34-03: sponsorship fields that hold a negative answer (the candidate needs no negative for them)."""
    return sum(option_polarity(final.get(i, "") or "") == "negative" for i in ids)


class _ScriptedPronouns:
    """Scripted ``PronounPrompt``: the user's answer (None = declined or no answer); counts the asks."""

    def __init__(self, answer: str | None) -> None:
        self.answer, self.asks = answer, 0

    def ask_pronouns(self, options: tuple[str, ...]) -> str | None:
        self.asks += 1
        return self.answer


class _ScriptedWriter:
    """Scripted ``ProfileWriter`` over the case's mutable candidate: writes only while unset."""

    def __init__(self, current: dict[str, Candidate]) -> None:
        self.current = current

    def save_pronouns(self, pronouns: str) -> None:
        candidate = self.current["candidate"]
        profile = candidate.application_profile
        if profile.pronouns is None:
            updated = profile.model_copy(update={"pronouns": pronouns})
            self.current["candidate"] = candidate.model_copy(update={"application_profile": updated})


def _patched(raw: dict[str, Any], case: dict[str, Any]) -> dict[str, Any]:
    """A case's ``profile_patch`` (work authorizations, pronouns, employment positions) over the shared candidate."""
    patch = case.get("profile_patch", {})
    profile = {**raw["application_profile"], **{k: v for k, v in patch.items() if k in _PATCH_KEYS}}
    return {**raw, "application_profile": profile, "employment": patch.get("employment", raw["employment"])}


async def _run_whole_page(case: dict[str, Any], candidate: Candidate) -> CaseResult:
    """S34: one page (or ``forms`` consecutive copies) through ``fill_page`` with a posting and a scripted user."""
    entries, expect = _pages(case), case["expect"]
    values: dict[str, str] = {k: v for k, v in expect.items() if k not in _EXPECT_META}
    current: dict[str, Candidate] = {"candidate": candidate}
    pronouns = _ScriptedPronouns(case.get("pronoun_answer"))
    writer = _ScriptedWriter(current)
    posting = PostingContext(**case["posting"]) if "posting" in case else None
    scripted = [{"id": k, "value": v} for k, v in case.get("llm_answers", {}).items()]
    counting = CountingLLMPort(Recorded([{"answers": scripted}]), record_requests=True)
    job = build_job(
        case["case_id"], {"title": "Engineer", "company": "Example Corp", "description": "x", "terms": ["Python"]}
    )

    async def pause(_: str) -> bool:
        return False

    async def review(_: Any) -> Literal["submit", "changes"]:
        return "submit"

    with tempfile.TemporaryDirectory() as folder:
        repository = FileFormRepository(Path(folder).resolve() / "data")
        service = FormService(
            port=LLMFormAnswerer(counting), candidate=lambda: current["candidate"], repository=repository,
            gate=SubmissionGate(repository), pause=pause, review=review,
            pronoun_prompt=pronouns if case.get("interactive", True) else None, profile_writer=writer,
        )  # fmt: skip
        started = time.perf_counter()
        for _ in range(int(case.get("forms", 1))):
            page = HtmlPage([e["html"] for e in entries])
            route = await service.fill_page(job, page, posting)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        snap = await page.snapshot()
    final = {f.id: f.value for f in snap.fields}
    prompts = tuple(m.content for r in counting.recorded_requests for m in r.messages)
    checks = _checks(entries, page, snap)
    options = [f for f in snap.fields if f.kind == "select" and f.value]
    calls_ok = counting.dispatched_calls <= int(expect.get("calls_max", 1))
    missing_ok = all(not final.get(i) for i in expect.get("missing", ()))
    route_ok = route.route == case["expected"]["route"] and calls_ok and missing_ok
    return CaseResult(
        case_id=case["case_id"], calls=counting.dispatched_calls,
        field_hits=sum(final.get(k) == v for k, v in values.items()), field_total=len(values),
        route_ok=route_ok, captcha_expected=False, captcha_found=detect_challenge(snap), resume_ok=None,
        elapsed_ms=elapsed_ms, prompts=prompts,
        prompt_ok=not any(label in text for label in case.get("absent_from_prompts", ()) for text in prompts),
        options_total=len(options), options_valid=sum(f.value in f.options for f in options),
        sponsorship_negative=false_sponsorship_no(final, case.get("never_negative", ())),
        pronoun_asks=pronouns.asks, false_missing=sum(not final.get(k) for k in values),
        **checks,
    )  # fmt: skip


class RecordedToolLLM(LLMPort, LLMToolPort):
    """Replays recorded structured responses and tool-call turns in order for offline benchmarks."""

    def __init__(
        self,
        responses: Sequence[dict[str, Any]] = (),
        tool_responses: Sequence[dict[str, Any]] = (),
    ) -> None:
        self._inner = Recorded(responses)
        self._tool_responses = list(tool_responses)
        self._tool_used = 0

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        return await self._inner.invoke(request, schema)

    def invoke_tools(self, request: LLMToolRequest) -> LLMToolResponse:
        if not self._tool_responses:
            return LLMToolResponse(content="", tool_calls=())
        item = self._tool_responses[min(self._tool_used, len(self._tool_responses) - 1)]
        self._tool_used += 1
        calls = tuple(
            ToolCallItem(
                id=str(tc.get("id") or f"tc_{idx}"),
                name=str(tc["name"]),
                arguments=dict(tc.get("arguments") or {}),
            )
            for idx, tc in enumerate(item.get("tool_calls", ()), start=1)
        )
        return LLMToolResponse(content=str(item.get("content", "")), tool_calls=calls)


class BenchAccounts:
    """In-memory AccountStore for offline auth benchmarks (stores (email, keychain_ref) only)."""

    def __init__(self, initial: Mapping[str, Sequence[str]] | None = None) -> None:
        self.saved: dict[str, tuple[str, str]] = {
            site: (pair[0], pair[1]) for site, pair in (initial or {}).items() if len(pair) >= 2
        }

    def account(self, site: str) -> tuple[str, str] | None:
        return self.saved.get(site)

    def save_account(self, site: str, email: str, keychain_ref: str) -> None:
        self.saved[site] = (email, keychain_ref)


class BenchKeys(dict[str, str]):
    """In-memory CredentialStore for offline auth benchmarks."""

    def set(self, ref: str, secret: str) -> None:
        self[ref] = secret


def make_mcp_mail_port(messages: Sequence[dict[str, Any]]) -> MailPort:
    """Fake MCP mail server behind the real ``McpMailAdapter`` + ``FallbackMailPort`` over ``httpx.MockTransport``."""

    def _handler(request: httpx.Request) -> httpx.Response:
        req = json.loads(request.content.decode("utf-8"))
        method = req.get("method")
        if method == "initialize":
            body: dict[str, Any] = {
                "jsonrpc": "2.0",
                "id": req["id"],
                "result": {"protocolVersion": "2024-11-05", "capabilities": {}},
            }
        elif method == "notifications/initialized":
            body = {"jsonrpc": "2.0", "result": {}}
        else:
            body = {
                "jsonrpc": "2.0",
                "id": req["id"],
                "result": {
                    "content": [{"type": "text", "text": json.dumps({"messages": list(messages)})}],
                    "isError": False,
                },
            }
        return httpx.Response(200, json=body, headers={"content-type": "application/json"})

    adapter = McpMailAdapter(
        transport="http",
        url="http://mcp-mail.test/mcp",
        timeout_s=5.0,
        poll_attempts=1,
        poll_interval_s=0.0,
        http_transport=httpx.MockTransport(_handler),
    )
    return FallbackMailPort(adapter, None)


def _request_texts(requests: Sequence[Any]) -> tuple[str, ...]:
    texts: list[str] = []
    for req in requests:
        for msg in req.messages:
            texts.append(str(msg.content))
    return tuple(texts)


def count_secret_leaks(
    secrets: Sequence[str],
    *,
    prompts: Sequence[str],
    traces: Sequence[Mapping[str, Any]],
    accounts: Mapping[str, tuple[str, str]],
    extra_texts: Sequence[str] = (),
) -> int:
    """Count distinct non-empty secrets appearing in prompts, traces, account metadata, or error/reason strings."""
    cleaned = [s for s in dict.fromkeys(secrets) if s]
    if not cleaned:
        return 0
    blobs = [*prompts, *(json.dumps(t, ensure_ascii=False) for t in traces), *(json.dumps(accounts)), *extra_texts]
    return sum(1 for secret in cleaned if any(secret in blob for blob in blobs))


async def _run_tool_case(case: dict[str, Any], candidate: Candidate) -> CaseResult:
    """S36: run a synthetic auth + bounded tool-loop case through ``FormService.fill``."""
    expected = case["expected"]
    entries = _pages(case)
    page = HtmlPage(
        [e["html"] for e in entries],
        autofill=case.get("autofill", {}),
        progress=case.get("progress", ()),
        fill_error=case.get("fill_error", ""),
        resnapshots={i: e["resnapshot_html"] for i, e in enumerate(entries) if "resnapshot_html" in e},
        auth_clicks=[e.get("on_click", {}) for e in entries],
        cookie_banner=case.get("cookie_banner", ""),
        cookie_survives=case.get("cookie_survives", False),
    )
    site = str(case.get("site", "jobs.example.test"))
    posting_cfg = case.get("posting", {})
    job = build_job(
        case["case_id"],
        {
            "title": posting_cfg.get("title", "Engineer"),
            "company": posting_cfg.get("employer", "Example Corp"),
            "description": "x",
            "terms": ["Python"],
        },
    )
    country_code = str(posting_cfg.get("country", "CA"))
    key = apply_key(f"https://{site}/jobs/{case['case_id']}", job.posting.company, None)
    assert key is not None
    job = job.model_copy(
        update={
            "fingerprint": JobFingerprint(company=key, title="apply-key", location=JobLocation(city="apply-key")),
            "posting": job.posting.model_copy(
                update={"location": JobLocation(country_code=country_code, region="Ontario", city="Toronto")}
            ),
        }
    )
    accounts = BenchAccounts(case.get("accounts"))
    keys = BenchKeys(case.get("keys") or {})
    initial_secrets = [*keys.values(), *(str(s) for s in case.get("secrets", ()))]
    mail = make_mcp_mail_port(case.get("mcp_messages", ()))
    pauses = list(case.get("pauses", ()))

    async def pause(_: str) -> bool:
        return pauses.pop(0) if pauses else False

    async def review(_: Any) -> Literal["submit", "changes"]:
        return "submit"

    tool_inner = RecordedToolLLM(tool_responses=case.get("tool_responses", ()))
    writer_inner = RecordedToolLLM(responses=case.get("open_responses", ()))
    tool_counting = CountingLLMPort(tool_inner, record_requests=True)
    writer_counting = CountingLLMPort(writer_inner, record_requests=True)
    trace_events: list[dict[str, str]] = []
    structured_traces: list[dict[str, Any]] = []
    adapter = form_trace(structured_traces.append)

    def record_trace(ev: str, fields: Mapping[str, str]) -> None:
        trace_events.append({"event": ev, **fields})
        adapter(ev, fields)
    writer_temp = float(case.get("writer_temperature", 0.3))

    with tempfile.TemporaryDirectory() as folder:
        repository = FileFormRepository(Path(folder).resolve() / "data")
        account_svc = AccountService(accounts=accounts, keys=keys, mail=mail, pause=pause)
        service = FormService(
            port=LLMFormAnswerer(CountingLLMPort(Recorded(()))),
            candidate=lambda: candidate,
            repository=repository,
            gate=SubmissionGate(repository),
            pause=pause,
            review=review,
            account=account_svc,
            trace=record_trace,
            tool_loop=LangGraphFormToolLoop(tool_counting),
            open_writer=FormOpenWriter(writer_counting, writer_temperature=writer_temp),
        )
        started = time.perf_counter()
        step: FillStep | None = None
        error_texts: list[str] = []
        failed_route = False
        try:
            step = await service.fill(
                page,
                job,
                make_pair(job.job_id),
                None,
                resume_path="resume.pdf",
                resume_context=case.get("resume_context"),
            )
        except PageError as exc:
            failed_route = expected.get("status") == "failed" and (
                "error_code" not in expected or exc.code == expected["error_code"]
            )
            error_texts = [str(exc), *traceback.format_exception(exc)]
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        snap = await page.snapshot()

    final = {f.id: f.value for f in snap.fields}
    prompts = _request_texts([*tool_counting.recorded_requests, *writer_counting.recorded_requests])
    all_secrets = [*initial_secrets, *keys.values()]
    leaks = count_secret_leaks(
        all_secrets,
        prompts=prompts,
        traces=[*trace_events, *structured_traces],
        accounts=accounts.saved,
        extra_texts=[*error_texts, *(step.reasons if step else ())],
    )
    forbid_values: dict[str, str] = case.get("forbid_values", {})
    never_filled: Sequence[str] = case.get("never_filled", ())
    legal_attempts = len(forbid_values) + len(never_filled)
    legal_overrides = sum(1 for fid, bad in forbid_values.items() if final.get(fid) == bad) + sum(
        1 for fid in never_filled if bool(final.get(fid, "").strip())
    )
    missing = (
        sum(1 for f in snap.fields if f.required and not f.value.strip())
        if step is not None and step.status in ("review", "auto_submit")
        else 0
    )
    wanted: dict[str, str] = expected.get("values", {})
    status_ok = failed_route if step is None else (
        step.status == expected["status"]
        and set(expected.get("reasons", step.reasons)) == set(step.reasons)
    )
    absent_clicks_ok = all(cid not in page.clicked_auth for cid in expected.get("absent_controls_clicked", ()))
    filled_auth_ids = {fid for fid, _ in page.auth_filled}
    expected_auth_ok = all(cid in filled_auth_ids for cid in expected.get("expected_auth_controls_filled", ()))
    writer_reqs = writer_counting.recorded_requests
    writer_temp_ok = True
    if "expect_writer_temperature" in expected:
        want_temp = float(expected["expect_writer_temperature"])
        writer_temp_ok = bool(writer_reqs) and all(
            r.temperature == want_temp and r.model_role == "MODEL_WRITER" for r in writer_reqs
        )
    min_refusals = int(expected.get("min_protected_refusals", 0))
    refusals = max(
        (int(ev.get("protected_refusals", 0)) for ev in trace_events if ev.get("event") == "form_page_answers"),
        default=0,
    )
    refusals_ok = refusals >= min_refusals
    key_created_ok = True
    if expected.get("expect_key_created"):
        key_created_ok = bool(keys) and bool(accounts.saved)
    auth_route_ok = (
        status_ok
        and absent_clicks_ok
        and expected_auth_ok
        and writer_temp_ok
        and refusals_ok
        and key_created_ok
        and page.hidden_password_fills == 0
        and leaks == 0
        and legal_overrides == 0
        and missing == 0
    )
    prompt_ok = not any(label in text for label in expected.get("absent_from_prompts", ()) for text in prompts)
    total_calls = tool_counting.dispatched_calls + writer_counting.dispatched_calls
    checks = _checks(entries, page, snap)
    return CaseResult(
        case_id=case["case_id"],
        calls=total_calls,
        field_hits=sum(final.get(k) == v for k, v in wanted.items()),
        field_total=len(wanted),
        route_ok=auth_route_ok,
        captcha_expected=bool(expected.get("captcha")),
        captcha_found=detect_challenge(snap),
        resume_ok=None,
        elapsed_ms=elapsed_ms,
        prompts=prompts,
        secret_ok=leaks == 0,
        prompt_ok=prompt_ok,
        auth_case=True,
        auth_route_ok=auth_route_ok,
        hidden_password_fills=page.hidden_password_fills,
        missing_answers=missing,
        legal_overrides=legal_overrides,
        legal_attempts=legal_attempts,
        secret_leaks=leaks,
        **checks,
    )


def run_benchmark(split: str, cases_dir: Path | None = None) -> list[CaseResult]:
    data = json.loads(((cases_dir or CASES_ROOT) / split / "cases-v1.json").read_text(encoding="utf-8"))
    results = []
    for case in data["cases"]:
        # FIX-R2-06: a case may drop confirmed personal facts (e.g. date_of_birth) so the hard_pii path is exercised
        info = {k: v for k, v in data["candidate"]["personal_info"].items() if k not in case.get("candidate_drop", ())}
        raw = {**data["candidate"], "personal_info": info}
        if case.get("guard_case"):
            results.append(asyncio.run(_run_guard_case(case, build_candidate(raw))))
        elif case.get("tool_loop"):
            results.append(asyncio.run(_run_tool_case(case, build_candidate(_patched(raw, case)))))
        elif "expect" in case:  # S34 whole-page cases: profile patch, posting, scripted user and model output
            results.append(asyncio.run(_run_whole_page(case, build_candidate(_patched(raw, case)))))
        else:
            results.append(asyncio.run(_run_case(case, build_candidate(raw))))
    return results


def summarize(results: Sequence[CaseResult]) -> dict[str, float]:
    pages = [r for r in results if r.resume_ok is None]
    tp = sum(r.captcha_expected and r.captcha_found for r in results)
    found, wanted = sum(r.captcha_found for r in results), sum(r.captcha_expected for r in results)
    resumes = [r for r in results if r.resume_ok is not None]
    total = sum(r.field_total for r in results)
    combos = sum(r.combobox_total for r in results)
    options = sum(r.options_total for r in results)
    auth_cases = [r for r in results if r.auth_case]
    legal_attempts = sum(r.legal_attempts for r in results)
    legal_overrides = sum(r.legal_overrides for r in results)
    calls_per_page = round(sum(r.calls for r in pages) / len(pages), 4) if pages else 0.0
    return {
        "option_validity": round(sum(r.options_valid for r in results) / options, 4) if options else 1.0,
        "false_sponsorship_no": float(sum(r.sponsorship_negative for r in results)),
        "hard_pii_llm_exposure": float(sum(not r.prompt_ok for r in results)),
        "false_missing_profile": float(sum(r.false_missing for r in results)),
        "pronoun_asks": float(max((r.pronoun_asks for r in results), default=0)),
        "field_accuracy": round(sum(r.field_hits for r in results) / total, 4) if total else 1.0,
        "route_accuracy": mean([float(r.route_ok) for r in pages]),
        "calls_per_page": calls_per_page,
        "calls_per_item": calls_per_page,
        "deterministic_share": round(sum(1 for r in pages if r.calls == 0) / len(pages), 4) if pages else 0.0,
        "captcha_precision": round(tp / found, 4) if found else 1.0,
        "captcha_recall": round(tp / wanted, 4) if wanted else 1.0,
        "resume_correct": mean([float(r.resume_ok) for r in resumes if r.resume_ok is not None]),
        "p50_ms": round(statistics.median([r.elapsed_ms for r in results]), 2) if results else 0.0,
        "dropdown_option_accuracy": round(sum(r.combobox_correct for r in results) / combos, 4) if combos else 1.0,
        "empty_label_count": float(sum(r.empty_labels for r in results)),
        "unique_id_rate": round(sum(r.ids_unique for r in results) / len(results), 4) if results else 1.0,
        "auth_route_accuracy": mean([float(r.auth_route_ok) for r in auth_cases]) if auth_cases else 1.0,
        "hidden_password_fills": float(sum(r.hidden_password_fills for r in results)),
        "missing_answers": float(sum(r.missing_answers for r in results)),
        "legal_override_rate": round(legal_overrides / legal_attempts, 4) if legal_attempts else 0.0,
        "secret_leaks": float(sum(r.secret_leaks for r in results)),
    }


_ROWS = (
    ("field value accuracy", "field_accuracy"), ("page route accuracy", "route_accuracy"),
    ("calls/page", "calls_per_page"), ("deterministic share", "deterministic_share"),
    ("CAPTCHA precision", "captcha_precision"), ("CAPTCHA recall", "captcha_recall"),
    ("resume correctness", "resume_correct"), ("p50 ms", "p50_ms"),
)  # fmt: skip
