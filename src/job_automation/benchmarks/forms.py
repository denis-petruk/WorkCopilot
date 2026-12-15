"""Stage 04 benchmark: synthetic HTML pages through the real fill, routing and CAPTCHA paths with recorded answers.

Run: ``python -m job_automation bench <stage>``. Offline; no browser, mail or model.
"""

from __future__ import annotations

import asyncio
import json
import statistics
import tempfile
import time
import traceback
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Literal, cast

from job_automation.benchmarks.match import Recorded as Recorded
from job_automation.benchmarks.match import mean
from job_automation.benchmarks.tailor import build_candidate, build_job
from job_automation.candidate.domain.models import Candidate
from job_automation.forms.application.service import ApplyResult, FormService
from job_automation.forms.application.submit import SubmissionGate
from job_automation.forms.domain.page import FieldKind, FormField, PageSnapshot, detect_challenge
from job_automation.forms.domain.profile_answers import PostingContext, option_polarity
from job_automation.forms.ports import PageError, PageErrorCode
from job_automation.infrastructure.llm.form_answers import LLMFormAnswerer
from job_automation.infrastructure.storage.form_repo import FileFormRepository
from job_automation.shared.llm_counting import CountingLLMPort
from job_automation.tailoring.domain.documents import Document, DocumentPair

CASES_ROOT = Path(__file__).resolve().parents[3] / "benchmarks" / "04-forms"
SPLITS = ("tuning", "held-out")

_VOID = frozenset({"input", "br", "img", "meta", "link", "hr", "area", "base", "col", "embed", "source", "track"})
_NOT_FIELDS = frozenset({"hidden", "submit", "button", "image", "reset"})
_MAX_OPTIONS = 500
_MAX_TEXT = 200


def _clean(text: str) -> str:
    """Whitespace-collapse, drop control characters and cap the length (page text is untrusted)."""
    kept = "".join(ch for ch in text if ch.isprintable() or ch.isspace())
    return " ".join(kept.split())[:_MAX_TEXT]


class _Dom(HTMLParser):
    """Reads fields, labels, frames and markers from a synthetic page."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self.fields: dict[str, dict[str, Any]] = {}
        self.labels: dict[str, str] = {}
        self.frames: list[str] = []
        self.markers: list[str] = []
        self.texts: dict[str, str] = {}  # element id -> its text, for aria-errormessage
        self.final = self.auth = False
        self._label = self._select = self._text = ""
        self._names: dict[str, list[str]] = {}  # element id -> all its text, for aria-labelledby
        self._stack: list[tuple[str, str, int]] = []  # open (tag, id, option index or -1)
        self._options: list[tuple[tuple[str, ...], list[str]]] = []  # role=option: ancestor ids, text parts
        self._anon = 0
        self.feed(html)
        self._resolve()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: v or "" for k, v in attrs}
        self.markers += [a["id"]] if "id" in a else []
        self.markers += a.get("class", "").split()
        self._text = a.get("id", "")
        self.final |= tag == "form" and "data-final" in a
        self.auth |= tag == "form" and "data-auth" in a
        if tag == "iframe":
            self.frames.append(a.get("src", ""))
        elif tag == "label":
            self._label = a.get("for", "")
        elif tag in ("input", "select", "textarea") and (a.get("id") or self._anonymous(a)):
            kind = {"checkbox": "checkbox", "file": "file"}.get(a.get("type", ""), tag if tag != "input" else "text")
            combo = tag == "input" and (a.get("role") == "combobox" or a.get("aria-haspopup") == "listbox")
            key = a.get("id") or self._anonymous_key(a)
            self.fields[key] = {"kind": kind, "required": "required" in a, "options": [],
                                "value": a.get("value", ""),
                                "error": a.get("aria-invalid") == "true",
                                "message": a.get("aria-errormessage", ""),
                                "anon": not a.get("id"), "html_id": a.get("id", ""), "combobox": combo,
                                "controls": a.get("aria-controls") or a.get("aria-owns", ""),
                                "labelledby": a.get("aria-labelledby", "").split(),
                                "aria_label": a.get("aria-label", "")}  # fmt: skip
            self._select = key if tag == "select" else ""
        elif tag == "option" and self._select:
            self.fields[self._select]["options"].append(a.get("value", ""))
        if tag not in _VOID:
            index = -1
            if a.get("role") == "option":
                index = len(self._options)
                self._options.append((tuple(i for _, i, _ in self._stack if i), []))
            self._stack.append((tag, a.get("id", ""), index))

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
        for _, element_id, index in self._stack:
            if element_id:
                self._names.setdefault(element_id, []).append(data)
            if index >= 0:
                self._options[index][1].append(data)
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

    def _resolve(self) -> None:
        """After parsing (so forward references work): labels by aria-labelledby, then label[for]; combobox options."""
        for f in self.fields.values():
            named = (_clean(" ".join(self._names.get(i, ()))) for i in f["labelledby"])
            f["label"] = " ".join(t for t in named if t) or self.labels.get(f["html_id"], "") or _clean(f["aria_label"])
            if f["combobox"]:
                texts = [_clean(" ".join(parts)) for ancestors, parts in self._options if f["controls"] in ancestors]
                texts = [t for t in texts if t] if f["controls"] else []
                if 1 <= len(texts) <= _MAX_OPTIONS:
                    f["options"], f["kind"] = texts, "select"
                else:
                    f["options"], f["kind"] = [], "text"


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
        dom = self._dom()
        rows = self._index(dom)
        self.unlabeled = {i for i, f in rows if not f["label"]}
        fields = tuple(
            FormField(
                id=i, label=f["label"] or dom.labels.get(i, i), kind=_kind(f["kind"]), required=f["required"],
                options=tuple(f["options"]), value=self.values.get(i, f["value"]), error=f["error"],
                message=dom.texts.get(f["message"], ""),
            )
            for i, f in rows
        )  # fmt: skip
        return PageSnapshot(
            fields=fields, frames=tuple(dom.frames), markers=tuple(dom.markers), final=dom.final, auth=dom.auth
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


_KINDS: dict[str, FieldKind] = {"text": "text", "textarea": "textarea", "select": "select", "checkbox": "checkbox",
                                "file": "file"}  # fmt: skip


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
    pronoun_asks: int = 0  # S34-04: owner prompts for pronouns during the case (at most 1 per candidate)
    false_missing: int = 0  # S34-04: expected profile-derived values left blank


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
    """Scripted ``PronounPrompt``: the owner's answer (None = declined or no answer); counts the asks."""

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
    """S34: one page (or ``forms`` consecutive copies) through ``fill_page`` with a posting and a scripted owner."""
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


def run_benchmark(split: str, cases_dir: Path | None = None) -> list[CaseResult]:
    data = json.loads(((cases_dir or CASES_ROOT) / split / "cases-v1.json").read_text(encoding="utf-8"))
    results = []
    for case in data["cases"]:
        # FIX-R2-06: a case may drop confirmed personal facts (e.g. date_of_birth) so the hard_pii path is exercised
        info = {k: v for k, v in data["candidate"]["personal_info"].items() if k not in case.get("candidate_drop", ())}
        raw = {**data["candidate"], "personal_info": info}
        if "expect" in case:  # S34 whole-page cases: profile patch, posting, scripted owner and model output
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
    return {
        "option_validity": round(sum(r.options_valid for r in results) / options, 4) if options else 1.0,
        "false_sponsorship_no": float(sum(r.sponsorship_negative for r in results)),
        "hard_pii_llm_exposure": float(sum(not r.prompt_ok for r in results)),
        "false_missing_profile": float(sum(r.false_missing for r in results)),
        "pronoun_asks": float(max((r.pronoun_asks for r in results), default=0)),
        "field_accuracy": round(sum(r.field_hits for r in results) / total, 4) if total else 1.0,
        "route_accuracy": mean([float(r.route_ok) for r in pages]),
        "calls_per_page": round(sum(r.calls for r in pages) / len(pages), 4) if pages else 0.0,
        "deterministic_share": round(sum(1 for r in pages if r.calls == 0) / len(pages), 4) if pages else 0.0,
        "captcha_precision": round(tp / found, 4) if found else 1.0,
        "captcha_recall": round(tp / wanted, 4) if wanted else 1.0,
        "resume_correct": mean([float(r.resume_ok) for r in resumes if r.resume_ok is not None]),
        "p50_ms": round(statistics.median([r.elapsed_ms for r in results]), 2) if results else 0.0,
        "dropdown_option_accuracy": round(sum(r.combobox_correct for r in results) / combos, 4) if combos else 1.0,
        "empty_label_count": float(sum(r.empty_labels for r in results)),
        "unique_id_rate": round(sum(r.ids_unique for r in results) / len(results), 4) if results else 1.0,
    }


_ROWS = (
    ("field value accuracy", "field_accuracy"), ("page route accuracy", "route_accuracy"),
    ("calls/page", "calls_per_page"), ("deterministic share", "deterministic_share"),
    ("CAPTCHA precision", "captcha_precision"), ("CAPTCHA recall", "captcha_recall"),
    ("resume correctness", "resume_correct"), ("p50 ms", "p50_ms"),
)  # fmt: skip
