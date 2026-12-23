"""In-memory HTML page fake for offline form-filling tests."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Literal, cast, get_args

from job_automation.forms.domain.page import FieldKind, FormField, PageSnapshot
from job_automation.forms.ports import PageError, PageErrorCode

_VOID = frozenset({"input", "br", "img", "meta", "link", "hr", "area", "base", "col", "embed", "source", "track"})
_MAX_OPTIONS = 500
_MAX_TEXT = 200
_HIDDEN_STYLE = re.compile(r"(?:display\s*:\s*none|visibility\s*:\s*hidden)", re.IGNORECASE)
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
    """Reads fields, labels, frames, markers and a sign-in page from a synthetic page."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self.fields: dict[str, dict[str, Any]] = {}
        self.labels: dict[str, str] = {}
        self.frames: list[str] = []
        self.markers: list[str] = []
        self.final = self.auth = False
        self._label = self._select = ""
        self._names: dict[str, list[str]] = {}
        self._stack: list[tuple[str, str, int, bool]] = []
        self._options: list[tuple[tuple[str, ...], list[str]]] = []
        self.feed(html)
        self._resolve()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: v or "" for k, v in attrs}
        vis = _is_visible(a, self._visible_here())
        self.markers += [a["id"]] if "id" in a else []
        self.markers += a.get("class", "").split()
        self.final |= tag == "form" and "data-final" in a
        self.auth |= tag == "form" and "data-auth" in a
        self._start_element(tag, a, vis)
        if tag not in _VOID:
            index = -1
            if a.get("role") == "option":
                index = len(self._options)
                self._options.append((tuple(i for _, i, _, _ in self._stack if i), []))
            self._stack.append((tag, a.get("id", ""), index, vis))

    def _visible_here(self) -> bool:
        return self._stack[-1][3] if self._stack else True

    def _start_element(self, tag: str, a: dict[str, str], vis: bool) -> None:
        control = tag in ("input", "select", "textarea")
        if tag == "iframe":
            self.frames.append(a.get("src", ""))
        elif tag == "label":
            self._label = a.get("for", "")
        elif control and a.get("type") == "password":
            self.auth |= vis
        elif control and a.get("id"):
            self._add_field(tag, a, vis)
        elif tag == "option" and self._select:
            self.fields[self._select]["options"].append(a.get("value", ""))

    def _add_field(self, tag: str, a: dict[str, str], vis: bool) -> None:
        kind = {"checkbox": "checkbox", "file": "file", "radio": "radio"}.get(
            a.get("type", ""), tag if tag != "input" else "text"
        )
        if kind != "file" and not vis:
            return
        key = a["id"]
        if kind == "radio" and key in self.fields and self.fields[key]["kind"] == "radio":
            if a.get("value"):
                self.fields[key]["options"].append(a["value"])
            self.fields[key]["required"] |= "required" in a
        else:
            self.fields[key] = _new_field(tag, kind, a, vis)
        self._select = key if tag == "select" else ""

    def handle_endtag(self, tag: str) -> None:
        if tag in _VOID:
            return
        for depth in range(len(self._stack) - 1, -1, -1):
            if self._stack[depth][0] == tag:
                del self._stack[depth:]
                break

    def handle_data(self, data: str) -> None:
        for _, element_id, index, _ in self._stack:
            if element_id:
                self._names.setdefault(element_id, []).append(data)
            if index >= 0:
                self._options[index][1].append(data)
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
    def _read_combobox(self, f: dict[str, Any]) -> None:
        texts = [_clean(" ".join(parts)) for ancestors, parts in self._options if f["controls"] in ancestors]
        texts = [t for t in texts if t] if f["controls"] else []
        if 1 <= len(texts) <= _MAX_OPTIONS:
            f["options"], f["kind"] = texts, "select"
        else:
            f["options"], f["kind"] = [], "text"

def _new_field(tag: str, kind: str, a: dict[str, str], vis: bool) -> dict[str, Any]:
    value = a.get("value", "")
    options: list[str] = []
    if kind == "radio":
        options = [value] if value else []
        value = value if "checked" in a else ""
    return {
        "kind": kind,
        "required": "required" in a,
        "options": options,
        "value": value,
        "error": a.get("aria-invalid") == "true",
        "html_id": a.get("id", ""),
        "combobox": tag == "input" and (a.get("role") == "combobox" or a.get("aria-haspopup") == "listbox"),
        # options shown only once the combobox opens; ``readonly`` is a static list, else type-ahead
        "live": a["data-fill-options"].split("|") if a.get("data-fill-options") else [],
        "editable": "readonly" not in a,
        "controls": a.get("aria-controls") or a.get("aria-owns", ""),
        "labelledby": a.get("aria-labelledby", "").split(),
        "aria_label": a.get("aria-label", ""),
        "visible": vis,
    }


def _kind(raw: str) -> FieldKind:
    return cast(FieldKind, raw) if raw in get_args(FieldKind) else "text"


@dataclass
class HtmlPage:
    """Fake live page over one or more synthetic HTML pages. ``advance`` moves to the next."""

    pages: Sequence[str]
    autofill: dict[str, str] = field(default_factory=dict)
    progress: Sequence[Literal["success", "unclear"]] = ()
    confirms: bool = True
    index: int = 0
    values: dict[str, str] = field(default_factory=dict)
    advanced: int = 0
    filled: list[str] = field(default_factory=list)
    fill_error: str = ""
    selected: dict[str, str] = field(default_factory=dict)
    _rows: dict[str, dict[str, Any]] = field(default_factory=dict)

    def _dom(self) -> _Dom:
        return _Dom(self.pages[min(self.index, len(self.pages) - 1)])

    def _index(self, dom: _Dom) -> list[tuple[str, dict[str, Any]]]:
        self._rows = dict(dom.fields)
        return list(dom.fields.items())

    def _go(self, index: int) -> None:
        self.index, self.values = index, {}
        self._rows = {}

    def _next(self) -> None:
        self._go(self.index + 1)

    async def snapshot(self) -> PageSnapshot:
        dom = self._dom()
        rows = self._index(dom)
        fields = tuple(
            FormField(
                id=i,
                label=f["label"] or dom.labels.get(i, i),
                kind=_kind(f["kind"]),
                required=f["required"],
                options=tuple(f["options"]),
                value=self.values.get(i, f["value"]),
                error=f["error"],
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
        )

    async def fill(self, field_id: str, value: str) -> None:
        if self.fill_error:
            raise PageError(cast(PageErrorCode, self.fill_error), "fill", field_id)
        if not self._rows:
            self._index(self._dom())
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
        self.advanced += 1
        self._next()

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

    async def wait_settle(self, timeout_ms: int = 4000) -> None:
        return None
