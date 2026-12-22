"""In-memory HTML page fake for offline form-filling tests."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Literal, cast, get_args

from job_automation.forms.domain.page import (
    AuthControl,
    AuthControlKind,
    AuthStepKind,
    FieldKind,
    FormField,
    PageSnapshot,
    classify_auth_page,
)
from job_automation.forms.ports import PageError, PageErrorCode, PageStep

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
        vis = _is_visible(a, self._visible_here())
        self.markers += [a["id"]] if "id" in a else []
        self.markers += a.get("class", "").split()
        self._text = a.get("id", "")
        self.final |= tag == "form" and "data-final" in a
        self.auth |= tag == "form" and "data-auth" in a
        self._start_element(tag, a, vis)
        click_index = self._add_clickable(tag, a) if vis and _is_clickable(tag, a) else -1
        if tag not in _VOID:
            index = -1
            if a.get("role") == "option":
                index = len(self._options)
                self._options.append((tuple(i for _, i, _, _, _ in self._stack if i), []))
            self._stack.append((tag, a.get("id", ""), index, vis, click_index))

    def _visible_here(self) -> bool:
        return self._stack[-1][3] if self._stack else True

    def _start_element(self, tag: str, a: dict[str, str], vis: bool) -> None:
        control = tag in ("input", "select", "textarea")
        if tag == "iframe":
            self.frames.append(a.get("src", ""))
        elif tag == "label":
            self._label = a.get("for", "")
        elif control and a.get("type") == "password":
            self._add_password(a, vis)
        elif control and (a.get("id") or self._anonymous(a)):
            self._add_field(tag, a, vis)
        elif tag == "option" and self._select:
            self.fields[self._select]["options"].append(a.get("value", ""))

    def _add_password(self, a: dict[str, str], vis: bool) -> None:
        self._raw_passwords.append({
            "id": self._next_auth_id(a.get("id", "")),
            "html_id": a.get("id", ""),
            "visible": vis,
            "labelledby": a.get("aria-labelledby", "").split(),
            "aria_label": a.get("aria-label", "") or a.get("name", ""),
        })

    def _add_field(self, tag: str, a: dict[str, str], vis: bool) -> None:
        kind = {"checkbox": "checkbox", "file": "file", "radio": "radio"}.get(
            a.get("type", ""), tag if tag != "input" else "text"
        )
        if kind != "file" and not vis:
            return
        key = a.get("id") or self._anonymous_key(a)
        if kind == "radio" and key in self.fields and self.fields[key]["kind"] == "radio":
            if a.get("value"):
                self.fields[key]["options"].append(a["value"])
            self.fields[key]["required"] |= "required" in a
        else:
            self.fields[key] = _new_field(tag, kind, a, vis)
        self._select = key if tag == "select" else ""

    def _add_clickable(self, tag: str, a: dict[str, str]) -> int:
        text_seed = a.get("value") or a.get("aria-label") or ""
        self._clickables.append({
            "id": self._next_auth_id(a.get("id", "")),
            "tag": tag,
            "type": a.get("type", ""),
            "role": a.get("role", ""),
            "parts": [text_seed] if text_seed else [],
        })
        return len(self._clickables) - 1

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
        if self._visible_here() and data.strip():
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
            self._name_option(data.strip())

    def _name_option(self, text: str) -> None:
        options = self.fields[self._select]["options"]
        if options and not options[-1]:
            options[-1] = text
        elif not options:
            options.append(text)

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
                self._read_combobox(f)
        passwords = [self._password_control(raw) for raw in self._raw_passwords]
        codes, other_inputs = self._code_controls()
        body_cue = _clean(" ".join(self._cue_parts))
        if body_cue:
            self.cues.append(body_cue)
        bare_cue = bool(_AUTH_CUE.search(body_cue)) and other_inputs == 0
        has_visible_pw = any(c.visible for c in passwords)
        buttons = self._button_controls()
        if has_visible_pw or buttons or bare_cue:
            buttons += self._continue_controls({c.id for c in buttons})
        emails: list[AuthControl] = []
        if has_visible_pw or buttons or any(c.visible for c in codes) or bare_cue:
            emails = self._email_controls()
        self.auth_controls = [*passwords, *codes, *buttons, *emails]
        self.auth_step = classify_auth_page(tuple(self.auth_controls), tuple(self.cues))
        self.auth = self.auth or has_visible_pw or self.auth_step != "none"

    def _read_combobox(self, f: dict[str, Any]) -> None:
        texts = [_clean(" ".join(parts)) for ancestors, parts in self._options if f["controls"] in ancestors]
        texts = [t for t in texts if t] if f["controls"] else []
        if 1 <= len(texts) <= _MAX_OPTIONS:
            f["options"], f["kind"] = texts, "select"
        else:
            f["options"], f["kind"] = [], "text"

    def _password_control(self, raw: dict[str, Any]) -> AuthControl:
        label = self._label_from(raw, "Password") or "Password"
        return AuthControl(id=raw["id"], kind="password", label=label, visible=raw["visible"])

    def _code_controls(self) -> tuple[list[AuthControl], int]:
        """The code boxes, and how many visible inputs have nothing to do with signing in."""
        codes: list[AuthControl] = []
        others = 0
        for key, f in self.fields.items():
            meta = _meta(f)
            if f["kind"] == "text" and (f["autocomplete"] == "one-time-code" or _CODE_META.search(meta)):
                codes.append(
                    AuthControl(id=f["html_id"] or key, kind="code", label=f["label"] or "Code", visible=f["visible"])
                )
            elif (
                f["visible"]
                and f["kind"] != "file"
                and f["input_type"] != "email"
                and not re.search(r"e-?mail|username|code|otp|token|passcode", meta)
            ):
                others += 1
        return codes, others

    def _button_controls(self) -> list[AuthControl]:
        has_native_submit = any(
            (b["tag"] == "button" and b["type"] != "button") or (b["tag"] == "input" and b["type"] == "submit")
            for b in self._clickables
        )
        controls: list[AuthControl] = []
        for b in self._clickables:
            text = _clean(" ".join(b["parts"]))
            if not text:
                continue
            if (b["tag"] == "button" or b["type"] == "submit") and _NEXT_BTN.search(text):
                self.has_next_button = True
            kind = _button_kind(b, text, has_native_submit)
            if kind is not None:
                controls.append(AuthControl(id=b["id"], kind=kind, label=text, visible=True))
        return controls

    def _continue_controls(self, claimed: set[str]) -> list[AuthControl]:
        labelled = ((b["id"], _clean(" ".join(b["parts"]))) for b in self._clickables if b["id"] not in claimed)
        return [
            AuthControl(id=ident, kind="submit_continue", label=text, visible=True)
            for ident, text in labelled
            if text and _CONT_BTN.search(text)
        ]

    def _email_controls(self) -> list[AuthControl]:
        return [
            AuthControl(id=f["html_id"] or key, kind="email", label=f["label"] or "Email", visible=True)
            for key, f in self.fields.items()
            if f["visible"]
            and f["kind"] == "text"
            and (f["input_type"] == "email" or f["autocomplete"] == "username" or re.search(r"e-?mail", _meta(f)))
        ]


def _is_clickable(tag: str, a: dict[str, str]) -> bool:
    button_input = tag == "input" and a.get("type") in ("submit", "button")
    return tag in ("button", "a") or button_input or a.get("role") in ("button", "tab", "link")


def _new_field(tag: str, kind: str, a: dict[str, str], vis: bool) -> dict[str, Any]:
    options = a["data-options"].split("|") if a.get("data-options") else []
    value = a.get("value", "")
    if kind == "radio":
        options = options or ([value] if value else [])
        value = value if "checked" in a else ""
    return {
        "kind": kind,
        "required": "required" in a,
        "options": options,
        "value": value,
        "error": a.get("aria-invalid") == "true",
        "message": a.get("aria-errormessage", ""),
        "anon": not a.get("id"),
        "html_id": a.get("id", ""),
        "combobox": tag == "input" and (a.get("role") == "combobox" or a.get("aria-haspopup") == "listbox"),
        # options shown only once the combobox opens; ``readonly`` is a static list, else type-ahead
        "live": a["data-fill-options"].split("|") if a.get("data-fill-options") else [],
        "editable": "readonly" not in a,
        "controls": a.get("aria-controls") or a.get("aria-owns", ""),
        "labelledby": a.get("aria-labelledby", "").split(),
        "aria_label": a.get("aria-label", ""),
        "visible": vis,
        "input_type": a.get("type", ""),
        "autocomplete": a.get("autocomplete", ""),
        "name": a.get("name", ""),
    }


def _meta(f: dict[str, Any]) -> str:
    return f"{f['input_type']} {f['name']} {f['html_id']} {f['autocomplete']} {f['label']}".lower()


def _button_kind(b: dict[str, Any], text: str, has_native_submit: bool) -> AuthControlKind | None:
    is_link = (
        b["tag"] == "a"
        or b["role"] in ("link", "tab")
        or (b["tag"] == "button" and b["type"] == "button" and has_native_submit)
    )
    if _SSO_BTN.search(text):
        return "sso"
    if _CODE_BTN.search(text):
        return "submit_code"
    if _REG_BTN.search(text):
        return "switch_register" if is_link else "submit_register"
    if _SIGN_BTN.search(text):
        return "switch_sign_in" if is_link else "submit_sign_in"
    return None


def _kind(raw: str) -> FieldKind:
    return cast(FieldKind, raw) if raw in get_args(FieldKind) else "text"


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

    def _go(self, index: int) -> None:
        self.index, self.values = index, {}
        self._ids, self._rows = {}, {}

    def _next(self) -> None:
        self._go(self.index + 1)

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

    def _auth_control(self, control_id: str, step: PageStep) -> None:
        """A missing or hidden control fails as the real page does; a hidden password box is counted."""
        ctrl = next((c for c in self._dom(count=False).auth_controls if c.id == control_id), None)
        if ctrl is None:
            raise PageError("field_missing", step, control_id)
        if not ctrl.visible:
            if ctrl.kind == "password":
                self.hidden_password_fills += 1
            raise PageError("hidden_input", step, control_id)

    async def click_auth(self, control_id: str) -> None:
        self._auth_control(control_id, "click")
        self.clicked_auth.append(control_id)
        page_idx = min(self.index, len(self.pages) - 1)
        mapping = self.auth_clicks[page_idx] if page_idx < len(self.auth_clicks) else {}
        delta = mapping.get(control_id, 0)
        if delta:
            self._go(max(0, self.index + int(delta)))

    async def fill_auth_control(self, control_id: str, value: str) -> None:
        self._auth_control(control_id, "login")
        self.auth_filled.append((control_id, value))

    async def wait_settle(self, timeout_ms: int = 4000) -> None:
        self.settles += 1
