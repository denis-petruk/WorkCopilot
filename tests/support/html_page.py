"""In-memory HTML page fake for offline form-filling tests."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Literal, cast

from job_automation.forms.domain.page import (
    AuthControl,
    AuthControlKind,
    AuthStepKind,
    FieldKind,
    FormField,
    PageSnapshot,
    classify_auth_page,
)
from job_automation.forms.ports import PageError, PageErrorCode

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
        self.texts: dict[str, str] = {}
        self.final = self.auth = self.has_next_button = False
        self.auth_controls: list[AuthControl] = []
        self.cues: list[str] = []
        self.auth_step: AuthStepKind = "none"
        self._label = self._select = self._text = ""
        self._names: dict[str, list[str]] = {}
        self._stack: list[tuple[str, str, int, bool, int]] = []
        self._options: list[tuple[tuple[str, ...], list[str]]] = []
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
                "id": self._next_auth_id(a.get("id", "")),
                "html_id": a.get("id", ""),
                "visible": vis,
                "labelledby": a.get("aria-labelledby", "").split(),
                "aria_label": a.get("aria-label", "") or a.get("name", ""),
            })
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
                        "kind": kind,
                        "required": "required" in a,
                        "options": opts,
                        "value": val,
                        "error": a.get("aria-invalid") == "true",
                        "message": a.get("aria-errormessage", ""),
                        "anon": not a.get("id"),
                        "html_id": a.get("id", ""),
                        "combobox": combo,
                        # options shown only once the combobox opens; ``readonly`` is a static list, else type-ahead
                        "live": a["data-fill-options"].split("|") if a.get("data-fill-options") else [],
                        "editable": "readonly" not in a,
                        "controls": a.get("aria-controls") or a.get("aria-owns", ""),
                        "labelledby": a.get("aria-labelledby", "").split(),
                        "aria_label": a.get("aria-label", ""),
                        "visible": vis,
                        "input_type": raw_type,
                        "autocomplete": a.get("autocomplete", ""),
                        "name": a.get("name", ""),
                    }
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
                "id": self._next_auth_id(a.get("id", "")),
                "tag": tag,
                "type": a.get("type", ""),
                "role": a.get("role", ""),
                "parts": [text_seed] if text_seed else [],
            })
        if tag not in _VOID:
            index = -1
            if a.get("role") == "option":
                index = len(self._options)
                self._options.append((tuple(i for _, i, _, _, _ in self._stack if i), []))
            self._stack.append((tag, a.get("id", ""), index, vis, click_index))

    @staticmethod
    def _anonymous(a: dict[str, str]) -> bool:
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


_KINDS: dict[str, FieldKind] = {
    "text": "text",
    "textarea": "textarea",
    "select": "select",
    "radio": "radio",
    "checkbox": "checkbox",
    "file": "file",
}


def _kind(raw: str) -> FieldKind:
    return _KINDS.get(raw, "text")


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
    fill_error: str = ""
    resnapshots: Mapping[int, str] = field(default_factory=dict)
    selected: dict[str, str] = field(default_factory=dict)
    unlabeled: set[str] = field(default_factory=set)
    auth_clicks: Sequence[Mapping[str, int]] = ()
    hidden_password_fills: int = 0
    clicked_auth: list[str] = field(default_factory=list)
    auth_filled: list[tuple[str, str]] = field(default_factory=list)
    settles: int = 0
    cookie_banner: str = ""
    cookie_survives: bool = False
    cookie_dismissals: int = 0
    navigation_guard: bool = False
    _snaps: dict[int, int] = field(default_factory=dict)
    _ids: dict[str, str] = field(default_factory=dict)
    _seq: int = 0
    _rows: dict[str, dict[str, Any]] = field(default_factory=dict)

    def _dom(self, *, count: bool = True) -> _Dom:
        index = min(self.index, len(self.pages) - 1)
        seen = self._snaps.get(index, 0)
        self._snaps[index] = seen + count
        html = self.resnapshots[index] if seen >= 1 and index in self.resnapshots else self.pages[index]
        return _Dom(html)

    def rewind(self) -> None:
        self._snaps.clear()

    def _fresh(self, key: str, taken: set[str]) -> str:
        if key not in self._ids:
            self._seq += 1
            while f"f{self._seq}" in taken:
                self._seq += 1
            self._ids[key] = f"f{self._seq}"
        return self._ids[key]

    def _index(self, dom: _Dom) -> list[tuple[str, dict[str, Any]]]:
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
                id=i,
                label=f["label"] or dom.labels.get(i, i),
                kind=_kind(f["kind"]),
                required=f["required"],
                options=tuple(f["options"]),
                value=self.values.get(i, f["value"]),
                error=f["error"],
                message=dom.texts.get(f["message"], ""),
                visible=bool(f.get("visible", True)),
            )
            for i, f in rows
        )
        return PageSnapshot(
            fields=fields,
            frames=tuple(dom.frames),
            markers=tuple(dom.markers),
            final=dom.final,
            auth=dom.auth,
            auth_step=dom.auth_step,
            auth_controls=tuple(dom.auth_controls),
            has_next_button=dom.has_next_button,
            cookie_banner_survived=bool(self.cookie_banner),
        )

    async def fill(self, field_id: str, value: str) -> None:
        if self.fill_error:
            raise PageError(cast(PageErrorCode, self.fill_error), "fill", field_id)
        if not self._rows:
            self._index(self._dom(count=False))
        row = self._rows.get(field_id)
        if row is not None and row["combobox"]:
            live = row["options"] or row["live"]
            if live and value not in live:  # the same context as ChromePage: type-ahead lists are counted only
                raise PageError(
                    "option_not_found", "fill", field_id, option_count=len(live), typeahead=row["editable"],
                    options=() if row["editable"] else tuple(live),
                )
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

    async def arm_confirmation(self) -> None:
        return None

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
