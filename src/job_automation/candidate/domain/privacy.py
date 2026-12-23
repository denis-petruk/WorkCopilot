"""Section headings and conservative redaction of hard identifiers."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import cast, overload
from urllib.parse import unquote, unquote_plus

import pycountry

from job_automation.shared.egress import EMAIL as _EMAIL
from job_automation.shared.egress import PHONE as _PHONE
from job_automation.shared.egress import Identifiers, mask, strip_placeholders

PLACEHOLDER_HARD_PII = "[REDACTED_HARD_PII]"

SECTION_ALIASES = {
    "experience": (
        "experience", "work experience", "professional experience", "relevant experience",
        "employment", "employment history", "work history", "career history", "internships",
    ),
    "projects": (
        "projects", "selected projects", "personal projects", "academic projects", "technical projects",
        "engineering projects", "software projects", "software engineering projects",
        *(
            f"software engineering {conjunction} {specialty} projects"
            for conjunction in ("&", "and")
            for specialty in ("ai", "data", "machine learning")
        ),
    ),
    "skills": ("skills", "technical skills", "core skills", "core competencies", "competencies"),
    "education": ("education", "educational background", "academic background"),
    "languages": ("languages",),
    "interests": ("interests", "interests and hobbies", "hobbies", "professional interests", "areas of interest"),
    "credentials": (
        "credentials", "certifications", "licenses", "licences", "licenses and certifications",
        "certifications and licenses", "licenses & certifications", "certifications & licenses",
        "professional certifications",
    ),
    "leadership": (
        "leadership",
        "technical leadership",
        "leadership & community involvement",
        "leadership and community involvement",
        "technical leadership & community involvement",
        "technical leadership and community involvement",
        "community involvement",
    ),
}
_OTHER_HEADINGS = (
    "about me", "achievements", "awards", "contact", "contact information", "contact & profile",
    "links",
    "continuing education", "continuing professional development", "continuing professional development (cpd)",
    "continuous professional development", "cpd", "portfolio", "professional development", "profile",
    "programming languages", "publications",
    "references", "summary", "professional summary", "volunteering", "volunteer experience", "objective",
)
HEADING_KEYS = {
    alias: key for key, aliases in SECTION_ALIASES.items() for alias in aliases
} | dict.fromkeys(_OTHER_HEADINGS)
_HEADING = re.compile(
    r"^(?P<label>" + "|".join(re.escape(alias) for alias in sorted(HEADING_KEYS, key=len, reverse=True))
    + r")(?:[ \t]*[:|][ \t]*|[ \t]+[-–—][ \t]+|$)(?P<inline>.*)$",
    re.IGNORECASE | re.ASCII,
)

_DASH_SEPARATORS = r"\-\u2010-\u2014\u2212"
_CAMEL_BOUNDARY = r"(?-i:(?<=[a-z0-9])(?=[A-Z]))"
_LABEL_START = rf"(?:(?<![^\W_])|{_CAMEL_BOUNDARY})"
_LABEL_END = rf"(?:(?![^\W_])|{_CAMEL_BOUNDARY})"
_LABEL_SEP = rf"(?:[{_DASH_SEPARATORS}_. /\t]+|{_CAMEL_BOUNDARY})"
_BIRTH_DATE_LABEL = (
    rf"(?:date{_LABEL_SEP}of{_LABEL_SEP}birth|year{_LABEL_SEP}of{_LABEL_SEP}birth|"
    rf"birth(?:{_LABEL_SEP})?(?:date|year)|d[. \t]*o[. \t]*b\.?|born)"
)
_GOVERNMENT_ID_LABEL = (
    rf"(?:passport(?!\.js)|(?:government(?:{_LABEL_SEP}issued)?|national|state){_LABEL_SEP}id|"
    rf"driver(?:(?:['’]|{_LABEL_SEP})?s)?{_LABEL_SEP}licen[cs]e|"
    rf"social{_LABEL_SEP}(?:security|insurance)|ssn|s\.s\.n\.?|sin|s\.i\.n\.?)"
    rf"(?:{_LABEL_SEP}(?:number|no\.?))?"
)
_OTHER_PRIVATE_LABEL = (
    rf"(?:criminal{_LABEL_SEP}(?:history|record)|credit{_LABEL_SEP}(?:score|report)|"
    rf"drug{_LABEL_SEP}tests?|security{_LABEL_SEP}clearance|medical{_LABEL_SEP}(?:history|record|details)|"
    rf"tax{_LABEL_SEP}(?:identification|id|number))"
)
_PRIVATE_LABEL = re.compile(
    rf"{_LABEL_START}(?:{_BIRTH_DATE_LABEL}|{_GOVERNMENT_ID_LABEL}|{_OTHER_PRIVATE_LABEL}){_LABEL_END}",
    re.IGNORECASE,
)
_HARD_PII_PATTERNS = (
    re.compile(
        rf"(?<![A-Za-z0-9.])\d{{3}}[{_DASH_SEPARATORS}. \t]+\d{{2}}[{_DASH_SEPARATORS}. \t]+\d{{4}}"
        r"(?![A-Za-z0-9]|\.[A-Za-z0-9])"
    ),
    re.compile(
        rf"(?<![A-Za-z0-9.])\d{{3}}[{_DASH_SEPARATORS} \t]+\d{{3}}[{_DASH_SEPARATORS} \t]+\d{{3}}"
        r"(?![A-Za-z0-9]|\.[A-Za-z0-9])"
    ),
)

_JOINED = re.compile(r"(?P<first>[A-Za-z ]+?)\s*(?:&|/|\band\b)\s*[A-Za-z]+(?: [A-Za-z]+){0,2}:?")


def resume_heading(line: str) -> re.Match[str] | None:
    normalized = " ".join(line.strip().split())
    while normalized:
        if normalized.startswith("**"):
            normalized = normalized.replace("**", "", 2).lstrip()
        elif normalized[0] in "•*#-–—|:":
            normalized = normalized[1:].lstrip()
        else:
            break
    if (found := _HEADING.fullmatch(normalized)) or not (joined := _JOINED.fullmatch(normalized)):
        return found
    return _HEADING.fullmatch(joined["first"])  # "Education & certifications" opens the education section


_URL = re.compile(
    r"https?://[^\s<>\"'|]+|(?<![\w@./-])(?![^\s<>\"'|/?#;]*@)(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+"
    r"[a-z]{2,}[^\s<>\"'|/?#;:]*(?::[^\s<>\"'|/?#;]*)?(?:[/?#;][^\s<>\"'|]*)?",
    re.IGNORECASE,
)
_UNCERTAIN_IDENTIFIER = re.compile(r"(?<![\w.])[0-9]{9}(?!\w|%|\.\w)")
def recognize_country_name(value: str) -> str | None:
    """Recognize a full country name or alpha-3 code, never a bare state code."""
    candidate = value.strip()
    if not 3 <= len(candidate) <= 64:
        return None
    try:
        country = pycountry.countries.lookup(candidate)
    except LookupError:
        return None
    name: object = getattr(country, "name", None)
    return name if isinstance(name, str) else None


_EXPLICIT_URL_DELIMITERS = {"<": ">", '"': '"', "'": "'"}


def _markdown_link_end(token: str) -> int | None:
    depth = 1
    for idx, ch in enumerate(token):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return idx
    return None


def trim_url_punctuation(token: str) -> str:
    while token and (token[-1] in ",;:" or
                     (token[-1] == "." and not token.endswith("..")) or
                     (token[-1] == ")" and token.count(")") > token.count("("))):
        token = token[:-1]
    return token


def url_spans(text: str) -> list[tuple[int, int]]:
    """Return URL spans so digit suffixes inside a URL are not treated as PII."""
    spans: list[tuple[int, int]] = []
    for match in _URL.finditer(text):
        start, end = match.start(), match.end()
        token = match.group()
        if start > 0 and end < len(text) and _EXPLICIT_URL_DELIMITERS.get(text[start - 1]) == text[end]:
            spans.append((start, end))
        elif start >= 2 and text[start - 2 : start] == "](" and (close := _markdown_link_end(token)) is not None:
            spans.append((start, start + close))
        else:
            spans.append((start, start + len(trim_url_punctuation(token))))
    return spans


def _protected_url_match(match: re.Match[str], value: str, spans: list[tuple[int, int]]) -> bool:
    for start, end in spans:
        if start <= match.start() and match.end() <= end:
            token = value[start:end]
            offset = match.start() - start
            # Query and fragment values may be identifiers, even on a recognized URL.
            if any(char in token[:offset] for char in "?#"):
                return False
            left = max((token.rfind(char, 0, offset) for char in "/?#=&"), default=-1) + 1
            right = min((pos for char in "/?#=&" if (pos := token.find(char, offset)) >= 0),
                        default=len(token))
            # Protect profile slugs only; an all-numeric path component is sensitive.
            return any(char.isalpha() for char in token[left:right])
    return False


def _sub_outside_urls(pattern: re.Pattern[str], value: str, replacement: str) -> tuple[str, int]:
    spans = url_spans(value)
    count = 0

    def replace(match: re.Match[str]) -> str:
        nonlocal count
        if _protected_url_match(match, value, spans):
            return match.group()
        count += 1
        return replacement

    return pattern.sub(replace, value), count


_URL_LONG_NUMERIC = re.compile(r"(?<![0-9])[0-9](?:[ .()\-]*[0-9]){8,}(?![0-9])")


def _numeric_identifier_is_sensitive(view: str, start: int, end: int) -> bool:
    prefix = view[:start]
    if "?" in prefix or "#" in prefix:
        return True
    scheme_end = prefix.find("://")
    authority_start = scheme_end + 3 if scheme_end >= 0 else 0
    path_start = view.find("/", authority_start)
    if path_start < 0 or start <= path_start:
        return True
    segment_start = max(prefix.rfind(char, authority_start) for char in "/:=&") + 1
    segment_end = next((i for i, ch in enumerate(view[end:], start=end) if ch in "/?#=&"), len(view))
    segment = view[segment_start:segment_end]
    dot = segment.rfind(".")
    if dot > 0 and end <= segment_start + dot:
        segment = segment[:dot]
    return not any(ch.isalpha() for ch in segment)


def _url_view_is_sensitive(view: str) -> bool:
    if (
        _PRIVATE_LABEL.search(view)
        or _EMAIL.search(view)
        or any(pattern.search(view) for pattern in _HARD_PII_PATTERNS)
    ):
        return True
    return any(
        not match.group().isdigit() or _numeric_identifier_is_sensitive(view, match.start(), match.end())
        for pattern in (_URL_LONG_NUMERIC, _PHONE)
        for match in pattern.finditer(view)
    )


def _fully_decoded(value: str, decode: Callable[[str], str] = unquote_plus) -> str:
    """Percent-decoded until nothing changes, so double encoding hides nothing."""
    while (decoded := decode(value)) != value:
        value = decoded
    return value


def _scrub_url_identifiers(text: str) -> tuple[str, bool]:
    """Remove URLs carrying sensitive numeric sequences, including encoded forms."""
    pieces: list[str] = []
    previous = 0
    changed = False
    for start, end in url_spans(text):
        token = text[start:end]
        scheme_end = token.find("://")
        authority_start = scheme_end + 3 if scheme_end >= 0 else 0
        authority_end = next(
            (i for i in range(authority_start, len(token)) if token[i] in "/?#"), len(token)
        )
        authority = _fully_decoded(token[authority_start:authority_end])
        decoded = _fully_decoded(token, unquote)
        views = (decoded, unquote_plus(decoded))
        pieces.append(text[previous:start])
        if (
            _URL_LONG_NUMERIC.search(authority)
            or _PHONE.search(authority)
            or any(_url_view_is_sensitive(view) for view in views)
        ):
            pieces.append(PLACEHOLDER_HARD_PII)
            changed = True
        else:
            pieces.append(token)
        previous = end
    pieces.append(text[previous:])
    return "".join(pieces), changed


def _decoded_label(label_text: str) -> str:
    """The line with its percent-encoded URLs decoded, so a label inside one is found."""
    decoded = label_text
    for start, end in reversed(url_spans(label_text)):
        decoded = decoded[:start] + _fully_decoded(label_text[start:end]) + decoded[end:]
    return decoded


def _wrapped_label(lines: Sequence[str], index: int, label_text: str) -> tuple[re.Match[str], str, int] | None:
    """A private label that starts at the end of this line and ends on one of the next two: the match, the
    joined text and how many of those lines it takes."""
    anchor = label_text[-64:]
    segments = [anchor]
    for offset, next_line in enumerate(lines[index + 1 : index + 3], start=1):
        stripped = next_line.strip()
        if not stripped or resume_heading(next_line) is not None:
            break
        segments.append(stripped)
        joined = " ".join(segments)
        wrapped = _PRIVATE_LABEL.search(joined)
        if wrapped is not None and wrapped.start() < len(anchor) < wrapped.end():
            return wrapped, joined, offset
    return None


def _hides_what_follows(label_text: str, matches: list[re.Match[str]]) -> bool:
    """A label that ends its text, or is followed by a separator, has its value on the lines below."""
    return any(
        not (tail := label_text[item.end():].lstrip()).rstrip(" \t>\"')]}.,;:/=") or tail.startswith((":", "#", "|"))
        for item in matches
    )


BULLET = re.compile(r"^\s*[•▪◦‣*\-–\x7f]\s+")
SOFTWARE = re.compile(  # what software is, soon after the label; anything else after it may be about the person
    r"(?:['’]s)?(?:[ \t]+[a-z-]+){0,2}[ \t]+(?:APIs?|apps?|applications?|calculators?|check(?:er|s)?|dashboards?|"
    r"databases?|feeds?|forms?|formats?|generators?|integrations?|library|modules?|pages?|parsers?|pipelines?|platforms?|"
    r"portals?|readers?|scanners?|search(?:es)?|schedul\w+|services?|software|systems?|tools?|validat\w+|waves?|workflows?)\b|"
    r"(?<=born)[ \t]+(?:from|out[ \t]of)\b",
    re.IGNORECASE,
)


def _is_work(line: str, label_text: str) -> bool:
    """A bullet about a thing named after a private label: "SIN wave generator", "Security clearance portal"."""
    return bool(BULLET.match(line)) and not re.search(r"\d{5}|\d[\d ./-]{6,}\d", label_text) and all(
        SOFTWARE.match(label_text, found.end()) for found in _PRIVATE_LABEL.finditer(label_text)
    )


def split_private_blocks(
    lines: Sequence[str], released: frozenset[str] = frozenset()
) -> tuple[list[str], list[str], bool]:
    """The lines to keep, with a placeholder for each block under a private label (up to the next heading); the lines
    those blocks held; and whether a title-like line was among them. ``released`` are lines the owner lets go."""
    kept: list[str] = []
    dropped: list[str] = []
    private = False
    uncertain = False
    index = 0
    while index < len(lines):
        line = lines[index]
        stripped = line.strip()
        heading = stripped.strip(" \t#*•-—–:|")
        label_text = stripped.lstrip(" \t#*•-—–:|")
        if resume_heading(line) is not None:
            private = False
        label_text_decoded = _decoded_label(label_text)
        match = None if _is_work(line, label_text_decoded) else _PRIVATE_LABEL.search(label_text_decoded)
        absorbed_lines = 0
        starts_line = match is not None and match.start() == 0
        hides = match is not None and _hides_what_follows(
            label_text_decoded, list(_PRIVATE_LABEL.finditer(label_text_decoded))
        )
        if match is None and label_text and (wrapped := _wrapped_label(lines, index, label_text)):
            match, joined, absorbed_lines = wrapped
            starts_line = len(label_text) <= 64 and match.start() == 0
            hides = _hides_what_follows(joined, [match])
        if match is not None:
            if not private:
                kept.append(PLACEHOLDER_HARD_PII + "\n")
            private = private or starts_line or hides
            dropped += lines[index : index + 1 + absorbed_lines]
        elif not private or stripped in released:
            kept.append(line)
        else:
            dropped.append(line)
            uncertain = uncertain or bool(heading)
        index += 1 + absorbed_lines
    return kept, dropped, uncertain


def redact_hard_pii(text: str) -> tuple[str, tuple[str, ...]]:
    text = text.replace("\x00", "")  # invisible, can split a number in two, and marks a set-aside number below
    blocked, _, uncertain = split_private_blocks(text.splitlines(keepends=True))
    value, url_redacted = _scrub_url_identifiers("".join(blocked))
    for pattern in _HARD_PII_PATTERNS:
        value = pattern.sub(PLACEHOLDER_HARD_PII, value)
    flags: list[str] = []
    if value != text:
        flags.append("hard_pii_redacted")
    value, count = _sub_outside_urls(_UNCERTAIN_IDENTIFIER, value, PLACEHOLDER_HARD_PII)
    if count or uncertain or url_redacted:
        flags.append("uncertain_sensitive_content_redacted")
    return value, tuple(flags)


def has_identifier_value(text: str) -> bool:
    """An ID-shaped number, or a private label followed by a digit-bearing value (not a mere mention)."""
    return any(p.search(text) for p in _HARD_PII_PATTERNS) or any(
        re.match(r"[^\n]{0,12}?\d", text[m.end():]) for m in _PRIVATE_LABEL.finditer(text)
    )


@dataclass(frozen=True, slots=True, repr=False)
class LocalPIIExtraction:
    """The contact details code read from the résumé itself."""

    email: str | None = None
    phone_number: str | None = None
    street: str | None = None
    unit: str | None = None
    city: str | None = None
    region: str | None = None
    postal_code: str | None = None
    country: str | None = None


def scrub_pii(text: str) -> str:
    """Hard identifiers, email addresses and phone numbers replaced by placeholders."""
    return mask(redact_hard_pii(text)[0], Identifiers())[0]


@overload
def sanitize_redacted_values(value: dict[str, object]) -> dict[str, object]: ...


@overload
def sanitize_redacted_values(value: str) -> str | None: ...


@overload
def sanitize_redacted_values(value: object) -> object: ...


def sanitize_redacted_values(value: object) -> object:
    """Clean wire data recursively while retaining input nulls and empty collections."""
    if isinstance(value, str):
        clean = strip_placeholders(scrub_pii(value)).strip()
        return clean if clean or not value.strip() else None
    if isinstance(value, list):
        return [
            cleaned
            for item in cast(list[object], value)
            if (cleaned := sanitize_redacted_values(item)) is not None or item is None
        ]
    if isinstance(value, dict):
        return {
            key: cleaned
            for key, item in cast(dict[str, object], value).items()
            if (cleaned := sanitize_redacted_values(item)) is not None or item is None
        }
    return value
