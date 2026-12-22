"""The egress guard: the candidate's known identifiers are replaced before any model request leaves.

Sources are expected to send clean text already; this is the second line of defence on every model port.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, fields, replace
from datetime import UTC, datetime
from typing import cast

from pydantic import BaseModel

from job_automation.shared.llm import (
    LLMChatMessage,
    LLMPort,
    LLMRequest,
    LLMResult,
    LLMToolPort,
    LLMToolRequest,
    LLMToolResponse,
)
from job_automation.shared.llm_trace import run_trace_fields

EMAIL = re.compile(r"(?i)[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(
    r"(?<![0-9_.])(?:"
    r"(?:\+|00)[ .(-]*[0-9](?:[ .()\-]*[0-9]){6,14}|"
    r"(?:\([0-9]{3}\)|[0-9]{3})[ .-]?[0-9]{3}[ .-]?[0-9]{4})"
    r"(?:[ \t]*(?:ext\.?|x)[ \t]*[0-9]{1,6})?(?!\w|\.\w)",
    re.IGNORECASE,
)
_DIGIT_RUN = re.compile(
    r"(?<![\w.,#$€£/\-])(?:\+ ?)?\(?\+?\d(?:[ \t\xa0.()/\-–—]{0,3}\d){5,18}(?![\w%]|[.,]\d)"
)
# A certificate, patent or licence number: an identifier of the work, not a way to reach anyone.
REFERENCE_NUMBER = re.compile(
    r"\b(?:patents?|certif\w*|credential|licen[cs]e|serial|registration|DOI|ISBN|ISSN)\b"
    r"(?:[^|·;\n]{0,30}?(?:\bid\b|\bno\b\.?|\bnumber\b|#|№))?\s*[:#]?\s*(?:[A-Z]{1,4}[- ]?)?\d[\d\-,]{3,}\d",
    re.IGNORECASE,
)
_CALL = re.compile(r"\b(?:call|phone|tel|telephone|mobile|cell|fax|whatsapp|text|sms)\b", re.IGNORECASE)
_PHONE_SHAPE = re.compile(
    r"\+|00|\(?[2-9]\d\d\)?[ .\-]?[2-9]\d\d[ .\-]?\d{4}$|\d{2,5}[ .]\d{3,5}(?:[ .\-]\d{2,5})*$|"
    r"\d{3}-\d{3}-\d{4}$|\d{4}[ \-]\d{4}$"
)
# Government numbers with a shape of their own, or named by the words before them.
GOVERNMENT_ID = re.compile(
    r"(?<![\w-])(?:\d{8}[- ]?[A-HJ-NP-TV-Z]|[XYZ][- ]?\d{7}[- ]?[A-Z]|"  # DNI, NIE
    r"(?-i:[A-Z]{2}) ?\d{2} ?\d{2} ?\d{2} ?(?-i:[A-D])|\d{7}(?-i:[A-W]{1,2})|"  # NI number, PPS
    r"(?-i:[A-Z]{5}\d{4}[A-Z]))(?![\w-])|"  # PAN
    r"(?:(?<=DBS )|(?<=DBS: )|(?<=DBS certificate: )|(?<=DBS certificate )|(?<=DBS no\. )|(?<=DBS number ))\d{8,14}|"
    r"(?:(?<=licence )|(?<=license )|(?<=licence: )|(?<=license: )|(?<=licence no\. )|(?<=licence number ))"
    r"(?=[A-Z0-9-]*\d{5})[A-Z0-9][A-Z0-9-]{5,}",
    re.IGNORECASE,
)


def reference_spans(text: str) -> list[tuple[int, int]]:
    """Certificate and patent numbers. A number shaped like a phone, or offered for calling, is not one."""
    found = []
    for match in REFERENCE_NUMBER.finditer(text):
        first = re.search(r"\d", match[0])
        start = match.start() + (first.start() if first else 0)
        if start and text[start - 1] == "+":
            continue
        run = re.match(r"\d[\d .()\-]*\d", text[start:])
        number = run[0] if run else ""
        digits = re.sub(r"\D", "", number)
        called = _CALL.search(text[max(0, match.start() - 25) : match.end()])
        if not called and not _PHONE_SHAPE.match(number) and not (digits and _national(digits)):
            found.append(match.span())
    return found


def blank_references(text: str) -> str:
    """The text with certificate and patent numbers blanked out, so they are not taken for phone numbers."""
    for start, end in reversed(reference_spans(text)):
        text = f"{text[:start]}{'x' * (end - start)}{text[end:]}"
    return text


# Digits that are not a phone number: dates, year lists, IP addresses and numbered standards.
_NOT_PHONE = re.compile(
    r"\b(?:(?:0?[1-9]|[12]\d|3[01])[./\-])?(?:0?[1-9]|1[0-2])[./\-](?:19|20)\d\d\b|"
    r"\b(?:19|20)\d\d[./\-](?:0[1-9]|1[0-2])(?:[./\-](?:0[1-9]|[12]\d|3[01]))?\b|"
    r"\b(?:19|20)\d\d(?:\s*[-–—/,;]?\s*(?:19|20)\d\d)+\b|\b(?:\d{1,3}\.){3}\d{1,3}\b|"
    r"\b(?:ISO|IEC|RFC|PCI|DIN|ГОСТ)(?:[ /\-]{1,2}(?:IEC|DSS))?[ \-]?\d{3,5}(?:[ /,\-]{1,2}\d{4,5})*\b"
)
_COUNTED = re.compile(
    r"\+?\s*(?:users|records|requests|rows|events|transactions|customers|messages|lines|downloads|visitors|"
    r"пользовател|записей|запросов|тенге|тг\b|₸|\$|€|£|USD|EUR|GBP|KZT)",
    re.IGNORECASE,
)
_QUANTITY = re.compile(r"\d{1,3}(?:\.\d{3})+|\d{0,4}00\s*[-–—]\s*\d{0,4}00")
_PLACEHOLDER = re.compile(
    r"\[(?:NAME|EMAIL|PHONE|ADDRESS|POSTAL_CODE|LINK|HANDLE|ID|REDACTED(?:_CONTACT|_HARD_PII)?|URL_\d+)\]"
)
_PROFILE_HOSTS = (
    "linkedin.com", "github.com", "gitlab.com", "twitter.com", "x.com", "medium.com", "kaggle.com",
    "huggingface.co", "stackoverflow.com", "behance.net", "dribbble.com",
)  # fmt: skip
# A URL, domain, handle or dotted account: a name inside one of these is masked in any case.
_LINKISH = re.compile(
    r"""(?:https?://|www\.)[^\s<>"'|)\]}]+|(?<![^\s(<"'|])@[\w.-]+|"""
    r"""(?<![^\s(<"'|])[\w-]+(?:[./_@][\w-]+)+(?:/[^\s<>"'|)\]}]*)?"""
)
_GENERIC_ACCOUNTS = frozenset({"info", "hello", "contact", "mail", "email", "jobs", "career", "careers", "work"})
_SUFFIXES = (
    ("street", "st"), ("avenue", "ave"), ("road", "rd"), ("boulevard", "blvd"), ("drive", "dr"),
    ("lane", "ln"), ("court", "ct"),
)  # fmt: skip


def phone_spans(text: str) -> list[tuple[int, int]]:
    """Digit runs that can be a phone number in any national format; dates and counted quantities are not."""
    plain = _NOT_PHONE.sub(lambda m: "x" * len(m[0]), blank_references(text))
    return [
        m.span() for m in _DIGIT_RUN.finditer(plain)
        if 7 <= sum(c.isdigit() for c in m[0]) <= 15
        and not _COUNTED.match(plain, m.end()) and not _QUANTITY.fullmatch(m[0])
    ]


def _national(run: str) -> bool:
    """A trunk-prefixed number (0..., or 7/8 and ten digits), safe to mask in any request."""
    digits = re.sub(r"\D", "", run)
    return (digits[0] == "0" and 9 <= len(digits) <= 12) or (digits[0] in "78" and len(digits) == 11)


def has_placeholder(text: str) -> bool:
    """True when text carries a redaction placeholder; such model output never goes into a document or form."""
    return bool(_PLACEHOLDER.search(text))


def strip_placeholders(text: str) -> str:
    return _PLACEHOLDER.sub("", text)


@dataclass(frozen=True, slots=True, repr=False)
class Identifiers:
    """What is known about the candidate. A multi-word name is a full name; a one-word name is a given or surname."""

    names: tuple[str, ...] = ()
    emails: tuple[str, ...] = ()
    phones: tuple[str, ...] = ()
    streets: tuple[str, ...] = ()
    postal_codes: tuple[str, ...] = ()
    links: tuple[str, ...] = ()
    handles: tuple[str, ...] = ()  # account names with no link: messaging apps

    def __add__(self, other: Identifiers) -> Identifiers:
        return Identifiers(*((*getattr(self, f.name), *getattr(other, f.name)) for f in fields(self)))


_CURRENT: ContextVar[Identifiers | None] = ContextVar("egress_identifiers", default=None)


@contextmanager
def known_identifiers(identifiers: Identifiers) -> Iterator[None]:
    """Add identifiers that only the current work knows (``load``, before any profile is stored)."""
    token = _CURRENT.set((_CURRENT.get() or Identifiers()) + identifiers)
    try:
        yield
    finally:
        _CURRENT.reset(token)


def loading() -> bool:
    """True while a résumé the owner has just reviewed is being read."""
    return _CURRENT.get() is not None


def fold_accents(text: str) -> str:
    """Accents dropped, one character for one character, so a match position carries back to the original."""
    out: list[str] = []
    for char in text:
        parts = unicodedata.normalize("NFD", char)
        out.append(parts[0] if len(parts) > 1 and all(map(unicodedata.combining, parts[1:])) else char)
    return "".join(out)


def bare_link(url: str) -> str:
    return re.sub(r"^(?:https?://)?(?:www\.)?", "", url.strip(), flags=re.IGNORECASE).rstrip("/")


def _handle(url: str) -> str | None:
    """The account name of a profile-site link (``linkedin.com/in/<handle>``, ``github.com/<handle>``)."""
    host, _, path = bare_link(url).partition("/")
    parts = [p for p in path.split("?")[0].split("/") if p]
    if not host.casefold().endswith(_PROFILE_HOSTS) or not parts:
        return None
    found = parts[1] if len(parts) > 1 and parts[0].casefold() in ("in", "users", "u") else parts[0]
    return found.lstrip("@") if len(found) >= 3 else None


def _words(values: tuple[str, ...], flags: int = re.IGNORECASE) -> re.Pattern[str] | None:
    """Longest first, each a whole word (an underscore also separates words)."""
    parts = sorted({v for v in values if v}, key=len, reverse=True)
    return re.compile(rf"(?<![^\W_])(?:{'|'.join(map(re.escape, parts))})(?![^\W_])", flags) if parts else None


def _joined_names(values: tuple[str, ...]) -> re.Pattern[str] | None:
    """Single names, also where PDF text runs words together. Long ones match anywhere; a short one needs a
    non-letter or a capital at each side, so "Will" leaves "Willing" alone."""
    parts = [
        re.escape(v) if len(v) >= 5
        else rf"(?:(?<![^\W\d_])|(?<=[a-z])){re.escape(v)}(?:(?![^\W\d_])|(?=[A-Z]))"
        for v in sorted({v for v in values if v}, key=len, reverse=True)
    ]
    return re.compile("|".join(parts)) if parts else None


def _phone_pattern(phone: str) -> str | None:
    """The same digits in any formatting, with or without the country code or trunk zero."""
    digits = re.sub(r"\D", "", phone)
    if len(digits) < 7:
        return None
    forms = {digits, digits.removeprefix("00"), digits.removeprefix("0")}
    if len(digits) > 10:
        forms |= {digits[-10:], "0" + digits[-10:]}
    joined = "|".join(r"[\s().\-–—/]*".join(f) for f in sorted(forms, key=len, reverse=True) if len(f) >= 7)
    return rf"(?<!\d)(?:(?:\+|00)[ .(-]*|\()?(?:{joined})(?!\d)"


def _street_pattern(street: str) -> str | None:
    tokens = [t.strip(".,") for t in street.split() if t.strip(".,")]
    if not tokens:
        return None
    parts = [re.escape(t) for t in tokens]
    for long, short in _SUFFIXES:
        if tokens[-1].casefold() in (long, short):
            parts[-1] = rf"(?:{long}|{short}\b\.?)"
    return r"(?<!\w)" + r"[\s,]+".join(parts) + r"(?!\w)"


@dataclass(slots=True)
class _Masking:
    """One text on its way through the masking passes, with a count of what each kind replaced."""

    text: str
    found: Counter[str] = field(default_factory=Counter)

    def sub(self, kind: str, pattern: re.Pattern[str] | str | None, flags: int = 0) -> None:
        if pattern is None:
            return
        self.text, count = re.subn(pattern, f"[{kind.upper()}]", self.text, flags=flags)
        if count:
            self.found[kind] += count

    def cut(self, kind: str, spans: list[tuple[int, int]]) -> None:
        for start, end in reversed(spans):
            self.text = f"{self.text[:start]}[{kind.upper()}]{self.text[end:]}"
        if spans:
            self.found[kind] += len(spans)

    def named(self, kind: str, pattern: re.Pattern[str] | None, *, inside: re.Pattern[str] | None = None) -> None:
        """Match with accents folded; replace in the original. ``inside`` limits the search to those matches."""
        if pattern is None:
            return
        folded = fold_accents(self.text)
        areas = [m.span() for m in inside.finditer(folded)] if inside else [(0, len(folded))]
        self.cut(kind, [m.span() for start, end in areas for m in pattern.finditer(folded, start, end)])


def _mask_contacts(masking: _Masking, identifiers: Identifiers) -> None:
    """Email addresses, links, phone numbers and government numbers."""
    masking.sub("email", _words(identifiers.emails))
    masking.sub("email", EMAIL)
    for link in sorted(identifiers.links, key=len, reverse=True):
        if bare := bare_link(link):
            tail = r"""(?![\w-]|\.\w)(?:[/?#][^\s<>"'|)\]}]*)?"""
            masking.sub("link", rf"(?<![\w.@-])(?:https?://)?(?:www\.)?{re.escape(bare)}{tail}", re.IGNORECASE)
    for phone in identifiers.phones:
        masking.sub("phone", _phone_pattern(phone))
    masking.sub("id", GOVERNMENT_ID)
    _mask_unknown_phones(masking)


def _mask_unknown_phones(masking: _Masking) -> None:
    """Any phone number, known or not."""
    numbers = reference_spans(masking.text)  # a certificate or patent number stays

    def generic_phone(match: re.Match[str]) -> str:
        if any(start < match.end() and match.start() < end for start, end in numbers):
            return match[0]
        masking.found["phone"] += 1
        return "[PHONE]"

    masking.text = PHONE.sub(generic_phone, masking.text)
    text = masking.text
    masking.cut("phone", [s for s in phone_spans(text) if _national(text[s[0] : s[1]])])


def _mask_address(masking: _Masking, identifiers: Identifiers) -> None:
    for street in identifiers.streets:
        masking.sub("address", _street_pattern(street), re.IGNORECASE)
    for code in identifiers.postal_codes:
        if compact := re.sub(r"[\s-]", "", code):
            body = re.escape(code) if compact.isdigit() else r"[\s-]*".join(map(re.escape, compact))
            masking.sub("postal_code", rf"(?<!\w){body}(?!\w)", re.IGNORECASE)


def _mask_full_names(masking: _Masking, names: tuple[str, ...]) -> None:
    for full in sorted((n for n in names if " " in n), key=len, reverse=True):
        pattern = r"\s*".join(map(re.escape, full.split()))  # also run together, as PDF text can be
        if len(full) < 8:  # too short to look for inside other words
            pattern = r"(?<!\w)" + r"\s+".join(map(re.escape, full.split())) + r"(?!\w)"
        masking.named("name", re.compile(pattern, re.IGNORECASE))


def _mask_name_parts(masking: _Masking, names: tuple[str, ...], parts: set[str]) -> None:
    """Given names and surnames on their own: in links, as whole words, and broken apart."""
    by_length = sorted(parts, key=len, reverse=True)
    if parts:  # short parts need a boundary inside a link; longer ones also match a joined handle
        inner = "|".join(
            re.escape(p) if len(p) >= 5 else rf"(?<![^\W\d_]){re.escape(p)}(?![^\W\d_])" for p in by_length
        )
        masking.named("name", re.compile(inner, re.IGNORECASE), inside=_LINKISH)
    # Case-sensitive for single names: a given name like "Will" must not eat the word "will".
    singles = {n for n in names if " " not in n}
    singles |= {p for n in singles for p in n.split("-") if len(p) > 2}
    masking.named("name", _joined_names(tuple(v for n in singles for v in (n, n.title(), n.upper()))))
    # Hyphenated at a line end, or letter-spaced.
    split = [r"[ \-\u00ad]{0,2}".join(map(re.escape, p)) for p in by_length if len(p) >= 4]
    if split:
        broken = re.compile(rf"(?<![^\W\d_])(?:{'|'.join(split)})(?![^\W\d_])", re.IGNORECASE)
        hits = broken.finditer(fold_accents(masking.text))
        # An unbroken word is judged above.
        masking.cut("name", [hit.span() for hit in hits if re.search(r"[ \-\u00ad]", hit[0])])


def _email_accounts(emails: tuple[str, ...], name_parts: set[str]) -> list[str]:
    """The part before the @, when it is distinctive enough to stand for the person."""
    ordinary = {*_GENERIC_ACCOUNTS, *map(str.casefold, name_parts)}
    accounts = []
    for email in emails:
        account = fold_accents(email.partition("@")[0])
        plain = account.isalpha() and len(account) < 5
        if len(account) >= 4 and not plain and account.casefold() not in ordinary:
            accounts.append(account)
    return accounts


def _mask_handles(masking: _Masking, identifiers: Identifiers, name_parts: set[str]) -> None:
    handles = [h for link in identifiers.links if (h := _handle(link))]
    handles += [h for h in identifiers.handles if len(h) >= 3]
    known = sorted({*handles, *_email_accounts(identifiers.emails, name_parts)}, key=len, reverse=True)
    if known:  # long ones are matched even when run together with the next word
        inner = "|".join(
            re.escape(k) if len(k) >= 5 else rf"(?<![^\W_]){re.escape(k)}(?![^\W_])" for k in known
        )
        masking.named("handle", re.compile(f"@?(?:{inner})", re.IGNORECASE))


def mask(text: str, identifiers: Identifiers) -> tuple[str, Counter[str]]:
    """Replace known identifiers, and any email address or phone number, with typed placeholders.

    The passes run in this order: each one sees what the earlier ones left.
    """
    masking = _Masking(text)
    _mask_contacts(masking, identifiers)
    _mask_address(masking, identifiers)
    masking.text = unicodedata.normalize("NFC", masking.text)
    names = tuple(fold_accents(" ".join(n.split())) for n in identifiers.names if len(n.strip()) > 1)
    words = {w for n in names for w in n.split()}
    parts = {p for w in words for p in (w, *w.split("-")) if len(p) > 2}
    _mask_full_names(masking, names)
    _mask_name_parts(masking, names, parts)
    _mask_handles(masking, identifiers, parts)
    return masking.text, masking.found


def _mask_value(value: object, identifiers: Identifiers, found: Counter[str]) -> object:
    if isinstance(value, str):
        clean, hits = mask(value, identifiers)
        found.update(hits)
        return clean
    if isinstance(value, list):
        return [_mask_value(item, identifiers, found) for item in value]
    if isinstance(value, dict):
        return {
            _mask_value(k, identifiers, found): _mask_value(v, identifiers, found) for k, v in value.items()
        }
    return value


class EgressGuard(LLMPort, LLMToolPort):
    """Wrap a model port: every system, user, tool-call and tool-result text is masked just before it leaves.

    ``identifiers`` is read on each call, and a failure to read it stops the call. ``record`` receives a count
    and the kinds, never a value.
    """

    def __init__(
        self,
        inner: LLMPort | LLMToolPort,
        identifiers: Callable[[], Identifiers] = Identifiers,
        *,
        record: Callable[[dict[str, object]], None] | None = None,
    ) -> None:
        self.inner, self._identifiers, self._record = inner, identifiers, record
        self.masked = 0

    def _known(self) -> Identifiers:
        return self._identifiers() + (_CURRENT.get() or Identifiers())

    def _report(self, found: Counter[str]) -> None:
        count = sum(found.values())
        self.masked += count
        if count and self._record is not None:
            self._record({
                "ts": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"), "event": "egress.masked",
                "count": count, "kinds": ",".join(sorted(found)), **run_trace_fields(),
            })  # fmt: skip

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        known, found = self._known(), Counter[str]()
        messages = tuple(
            m.model_copy(update={"content": _mask_value(m.content, known, found)}) for m in request.messages
        )
        prompt, hits = mask(request.prompt, known)
        if not messages:  # otherwise the prompt repeats the messages: mask it, count them once
            found.update(hits)
        self._report(found)
        clean = request.model_copy(update={"messages": messages, "prompt": prompt})
        return await cast(LLMPort, self.inner).invoke(clean, schema)

    def invoke_tools(self, request: LLMToolRequest) -> LLMToolResponse:
        if not isinstance(self.inner, LLMToolPort):
            raise TypeError(f"{type(self.inner).__name__} does not implement LLMToolPort")
        known, found = self._known(), Counter[str]()
        messages: list[LLMChatMessage] = []
        for message in request.messages:
            calls = tuple(
                c.model_copy(update={"arguments": _mask_value(c.arguments, known, found)}) for c in message.tool_calls
            )
            content = _mask_value(message.content, known, found)
            messages.append(message.model_copy(update={"content": content, "tool_calls": calls}))
        self._report(found)
        return self.inner.invoke_tools(replace(request, messages=tuple(messages)))


__all__ = [
    "EMAIL", "GOVERNMENT_ID", "PHONE", "REFERENCE_NUMBER", "EgressGuard", "Identifiers", "bare_link",
    "blank_references", "fold_accents", "has_placeholder", "known_identifiers", "loading", "mask", "phone_spans",
    "reference_spans", "strip_placeholders",
]  # fmt: skip
