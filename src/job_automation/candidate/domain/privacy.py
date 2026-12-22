"""Local-only contact extraction and conservative sensitive-content redaction."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import cast, overload
from urllib.parse import unquote, unquote_plus

import pycountry

from job_automation.shared.egress import EMAIL as _EMAIL
from job_automation.shared.egress import PHONE as _PHONE
from job_automation.shared.egress import blank_references, reference_spans, strip_placeholders

PLACEHOLDER_HARD_PII = "[REDACTED_HARD_PII]"
PLACEHOLDER_CONTACT = "[REDACTED_CONTACT]"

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
    rf"(?:passport|(?:government(?:{_LABEL_SEP}issued)?|national|state){_LABEL_SEP}id|"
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

def resume_heading(line: str) -> re.Match[str] | None:
    normalized = " ".join(line.strip().split())
    while normalized:
        if normalized.startswith("**"):
            normalized = normalized.replace("**", "", 2).lstrip()
        elif normalized[0] in "•*#-–—|:":
            normalized = normalized[1:].lstrip()
        else:
            break
    return _HEADING.fullmatch(normalized)


_URL = re.compile(
    r"https?://[^\s<>\"'|]+|(?<![\w@./-])(?![^\s<>\"'|/?#;]*@)(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+"
    r"[a-z]{2,}[^\s<>\"'|/?#;:]*(?::[^\s<>\"'|/?#;]*)?(?:[/?#;][^\s<>\"'|]*)?",
    re.IGNORECASE,
)
_UNCERTAIN_IDENTIFIER = re.compile(r"(?<![\w.])[0-9]{9}(?!\w|%|\.\w)")
_CONTACT_LINE = re.compile(
    r"(?im)^[ \t]*[•*#-]*[ \t]*(?P<label>e-?mail|phone(?: number)?|mobile|telephone|address|"
    r"street address|mailing address|city|province|state|country|postal code|zip(?: code)?|"
    r"street number|street name|apartment|unit|location)"
    r"(?:[ \t]*[:|][ \t]*|[ \t]*(?=\r?$))(?P<newline>\r?\n[ \t]*)?(?P<value>\S[^\r\n]*)",
)
_STREET_LINE = re.compile(
    r"(?im)^[ \t]*(?P<number>[0-9]+)[ \t]+(?P<street>[\w][^\r\n,]*?"
    r"[ \t]+(?:street|st|avenue|ave|road|rd|boulevard|blvd|drive|dr|lane|ln|way|court|ct|"
    r"crescent|cres|place|pl|circle|terrace|trail|parkway|pkwy|square))\.?"
    r"(?:[ \t]*,?[ \t]+(?:apt\.?|apartment|unit|suite|#)[ \t]*(?P<unit>[\w-]+))?"
    r"(?:[ \t]*,(?P<locality>[^\r\n]+))?[ \t]*(?=\r?$)",
)
_UNIT_LINE = re.compile(
    r"(?im)^[ \t]*(?:apt\.?|apartment|unit|suite|#)[ \t]*[:#]?[ \t]*(?P<unit>[A-Za-z0-9][\w-]*)[ \t]*(?=\r?$)",
)
_CA_POSTAL = r"[A-Z][0-9][A-Z][ -]?[0-9][A-Z][0-9]"
_US_POSTAL = r"[0-9]{5}(?:-[0-9]{4})?"
_POSTAL_ONLY_LINE = re.compile(rf"^[ \t]*(?P<postal>{_CA_POSTAL}|{_US_POSTAL})[ \t]*$")
_CITY_REGION_LINE = re.compile(
    r"^[ \t]*(?P<city>[^\W\d_]+(?:[ .’'-]+[^\W\d_]+)*?)[ \t]*,[ \t]*(?P<province>[A-Z]{2})"
    r"(?:[ \t,]+(?P<country>(?i:Canada|USA|United States)))?[ \t]*$",
)
_LOCALITY_LINE = re.compile(
    rf"^[ \t]*(?P<city>[^\W\d_]+(?:[ .’'-]+[^\W\d_]+)*?)"
    rf"(?:[ \t,]+(?P<province>[A-Z]{{2}}))?[ \t,]+(?P<postal>{_CA_POSTAL}|{_US_POSTAL})"
    r"(?:[ \t,]+(?P<country>(?i:Canada|USA|United States)))?[ \t]*$",
)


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


_CONTACT_ALIASES = {
    "e-mail": "email", "email": "email", "phone": "phone_number", "mobile": "phone_number",
    "telephone": "phone_number", "street address": "address", "mailing address": "address",
    "state": "province", "zip": "postal_code", "zip code": "postal_code", "unit": "apartment",
}
_ADDRESS_FIELDS = frozenset({"address", "location"})
_CONTACT_HEADINGS = frozenset({"contact", "contact information", "contact & profile"})
_LEADING_SEPARATORS = " \t•·*-–—|:;,"
_SEGMENT_SEPARATORS = ("|", ";", "·", "•")


def _not_a_number(match: re.Match[str]) -> bool:
    """"Mobile: Kotlin, Swift" is a skills line: a phone label needs digits."""
    label = match["label"].lower()
    return _CONTACT_ALIASES.get(label, label) in ("phone", "phone_number", "phone number") and not any(
        c.isdigit() for c in match["value"]
    )


@dataclass(frozen=True, slots=True, repr=False)
class LocalPIIExtraction:
    email: str | None = None
    phone_number: str | None = None
    street: str | None = None
    unit: str | None = None
    city: str | None = None
    region: str | None = None
    postal_code: str | None = None
    country: str | None = None
    llm_safe_text: str = ""
    sensitivity_flags: tuple[str, ...] = ()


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


def _search_outside_urls(pattern: re.Pattern[str], value: str) -> re.Match[str] | None:
    spans = url_spans(value)
    return next((match for match in pattern.finditer(value) if not _protected_url_match(match, value, spans)), None)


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
        authority = token[authority_start:authority_end]
        while (unquoted := unquote_plus(authority)) != authority:
            authority = unquoted
        decoded = token
        while (unquoted := unquote(decoded)) != decoded:
            decoded = unquoted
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
        token = label_text[start:end]
        while (unquoted := unquote_plus(token)) != token:
            token = unquoted
        decoded = decoded[:start] + token + decoded[end:]
    return decoded


def _wrapped_label(lines: list[str], index: int, label_text: str) -> tuple[re.Match[str], str, int] | None:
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


def _redact_private_blocks(text: str) -> tuple[str, bool]:
    """Drop the lines under a private label up to the next heading; true when a title-like line was dropped."""
    kept: list[str] = []
    private = False
    uncertain = False
    lines = text.splitlines(keepends=True)
    index = 0
    while index < len(lines):
        line = lines[index]
        stripped = line.strip()
        heading = stripped.strip(" \t#*•-—–:|")
        label_text = stripped.lstrip(" \t#*•-—–:|")
        if resume_heading(line) is not None:
            private = False
        label_text_decoded = _decoded_label(label_text)
        match = _PRIVATE_LABEL.search(label_text_decoded)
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
        elif not private:
            kept.append(line)
        elif heading:
            uncertain = True
        index += 1 + absorbed_lines
    return "".join(kept), uncertain


def redact_hard_pii(text: str) -> tuple[str, tuple[str, ...]]:
    blocked, uncertain = _redact_private_blocks(text)
    value, url_redacted = _scrub_url_identifiers(blocked)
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


def _line_ending(line: str) -> str:
    return line[len(line.rstrip("\r\n")):]


def _body(line: str) -> str:
    return line[: len(line) - len(_line_ending(line))]


def _strip_markers(text: str) -> str:
    cleaned = text.replace(PLACEHOLDER_HARD_PII, " ").replace(PLACEHOLDER_CONTACT, " ")
    return re.sub(r"[ \t]{2,}", " ", cleaned).strip(" \t|,;·•")


def _strip_leading_separators(text: str) -> str:
    return text.lstrip(_LEADING_SEPARATORS)


def _clean_contact_probe(text: str) -> str:
    cleaned = text.strip()
    while True:
        updated = cleaned.lstrip(_LEADING_SEPARATORS + "_")
        for marker in ("**", "__", "*", "_"):
            if len(updated) > len(marker) * 2 and updated.startswith(marker) and updated.endswith(marker):
                updated = updated[len(marker) : -len(marker)].strip()
        updated = updated.rstrip("*_ \t")
        if updated == cleaned:
            return updated
        cleaned = updated


def _strip_leading_markers(text: str) -> str:
    cleaned = text
    while True:
        trimmed = _strip_leading_separators(cleaned)
        if trimmed.startswith(PLACEHOLDER_HARD_PII):
            cleaned = trimmed[len(PLACEHOLDER_HARD_PII) :]
        elif trimmed.startswith(PLACEHOLDER_CONTACT):
            cleaned = trimmed[len(PLACEHOLDER_CONTACT) :]
        else:
            return trimmed.rstrip(" \t|;*•·_")


def _scrubbed_line(had_hard_pii: bool) -> str:
    return f"{PLACEHOLDER_HARD_PII} {PLACEHOLDER_CONTACT}" if had_hard_pii else PLACEHOLDER_CONTACT


def _contact_field(match: re.Match[str]) -> str:
    label = match["label"].lower()
    return _CONTACT_ALIASES.get(label, label.replace(" ", "_"))


def _is_split(text: str) -> bool:
    return any(separator in text for separator in _SEGMENT_SEPARATORS)


def _probe_candidates(working: str) -> tuple[list[tuple[str, str, str]], bool]:
    """(probe, text before it, separator) for a label that the next line may complete, and whether a trimmed
    tail held hard PII."""
    tokens = re.split(r"([ \t]*[|;·•][ \t]*)", working)
    trailing_had_hard = False
    while tokens and not _strip_leading_markers(tokens[-1]):
        trailing_had_hard = trailing_had_hard or (PLACEHOLDER_HARD_PII in tokens[-1])
        del tokens[-2:]
    probe = _strip_leading_markers("".join(tokens))
    candidates: list[tuple[str, str, str]] = []
    if probe and _CONTACT_LINE.fullmatch(probe) is None:
        candidates.append((probe, "", ""))
        if len(tokens) >= 3:
            tail = tokens[-1]
            if heading := resume_heading(tail):
                tail = heading["inline"]
            tail_probe = _strip_leading_markers(tail)
            if tail_probe and _CONTACT_LINE.fullmatch(tail_probe) is None:
                candidates.append((tail_probe, "".join(tokens[:-2]), tokens[-2]))
    return candidates, trailing_had_hard


def _value_line(lines: list[str], index: int) -> tuple[int, bool] | None:
    """The first line after ``index`` that is more than a redaction marker, and whether hard PII lay between."""
    intervening_hard_pii = False
    for position in range(index + 1, len(lines)):
        body = _body(lines[position])
        if body.strip() and not _strip_markers(body) and PLACEHOLDER_HARD_PII in body:
            intervening_hard_pii = True
            continue
        return position, intervening_hard_pii
    return None


class _ContactScrubber:
    """Walks the lines once: it removes the contact details and remembers what it removed."""

    def __init__(self, lines: list[str], *, allow_header_location: bool) -> None:
        self.lines = lines
        self.contacts: dict[str, str] = {}
        self.processed: list[str] = []
        self.in_address_block = False
        self.in_contact_heading = False
        self.in_header = allow_header_location
        self.header_nonempty_lines = 0

    def scrub(self) -> str:
        index = 0
        while index < len(self.lines):
            index = self._line(index)
        return "".join(self.processed)

    def _blank_line(self) -> None:
        if self.contacts or self.in_address_block or self.in_contact_heading:
            self.in_header = False
        self.in_address_block = False
        self.in_contact_heading = False

    def _enter_heading(self, body: str, label: str, inline: str) -> tuple[str, str]:
        """Note which section starts; return the text after the heading and what goes before it."""
        self.in_address_block = False
        self.in_contact_heading = label.lower() in _CONTACT_HEADINGS
        if not self.in_contact_heading:
            self.in_header = False
        return inline, body[: len(body) - len(inline)] if body.endswith(inline) else f"{label}: "

    def _count_header_line(self, body: str) -> bool:
        """True while the line may still belong to the contact header."""
        if self.in_header:
            self.header_nonempty_lines += 1
        return self.in_header and self.header_nonempty_lines <= 8 and (len(self.lines) > 1 or _is_split(body))

    def _line(self, index: int) -> int:
        """Scrub the line at ``index``, with the next one when they belong together; return where to go on."""
        line = self.lines[index]
        ending = _line_ending(line)
        body = _body(line)
        if not body.strip():
            self._blank_line()
            self.processed.append(line)
            return index + 1
        if not _strip_markers(body):
            self.processed.append(line)
            return index + 1

        target, prefix = body, ""
        heading = resume_heading(body)
        if heading is not None:
            target, prefix = self._enter_heading(body, heading["label"], heading["inline"])
            if not _strip_markers(target):
                self.processed.append(line)
                return index + 1

        in_header_line = self._count_header_line(body)
        has_hard_pii = PLACEHOLDER_HARD_PII in body
        candidates, trailing_had_hard = _probe_candidates(self._scrub_email_phone(target))
        if candidates and (
            resumed := self._continuation(index, candidates, prefix, has_hard_pii, trailing_had_hard)
        ):
            return resumed

        was_in_address = self.in_address_block
        scrubbed, matched_address = self._fragment(
            target, contact_heading=self.in_contact_heading, header_line=in_header_line,
        )
        if not matched_address and was_in_address:
            if heading is None and body[0] in (" ", "\t"):
                scrubbed = _scrubbed_line(has_hard_pii)
            else:
                self.in_address_block = False

        if scrubbed == target:
            self.processed.append(line)
        elif not _strip_markers(scrubbed):
            self.processed.append(_scrubbed_line(has_hard_pii or PLACEHOLDER_HARD_PII in scrubbed) + ending)
        else:
            self.processed.append(prefix + scrubbed + ending)
        return index + 1

    def _continuation(
        self, index: int, candidates: list[tuple[str, str, str]], prefix: str, has_hard_pii: bool,
        trailing_had_hard: bool,
    ) -> int | None:
        """A contact label whose value is on the next line: scrub both, or return None."""
        found = _value_line(self.lines, index)
        if found is None:
            return None
        position, intervening_hard_pii = found
        body, ending = _body(self.lines[position]), _line_ending(self.lines[position])
        probe = _strip_markers(body)
        if not probe or resume_heading(body) is not None:
            return None
        tail_had_hard = intervening_hard_pii or trailing_had_hard or (PLACEHOLDER_HARD_PII in body)
        for candidate, head, separator in candidates:
            match = _CONTACT_LINE.fullmatch(candidate + "\n" + probe)
            if match is None or _not_a_number(match):
                continue
            field = _contact_field(match)
            self._record(field, _clean_contact_probe(match["value"]))
            had_hard = has_hard_pii or tail_had_hard
            if head:
                scrubbed_head, _ = self._fragment(head, contact_heading=self.in_contact_heading)
                if _strip_leading_separators(_strip_markers(scrubbed_head)):
                    self.processed.append(
                        f"{prefix}{scrubbed_head}{separator}{_scrubbed_line(tail_had_hard)}{ending}"
                    )
                else:
                    self.processed.append(_scrubbed_line(had_hard or PLACEHOLDER_HARD_PII in scrubbed_head) + ending)
            else:
                self.processed.append(_scrubbed_line(had_hard) + ending)
            self.in_address_block = field in _ADDRESS_FIELDS
            return position + 1
        return None

    def _record(self, field: str, value: str) -> None:
        if PLACEHOLDER_HARD_PII in value or PLACEHOLDER_CONTACT in value:
            return
        if field not in ("email", "phone_number"):
            self.contacts.setdefault(field, value)
        elif found := (_EMAIL.search(value) if field == "email" else _search_outside_urls(_PHONE, value)):
            self.contacts.setdefault(field, found[0])

    def _scrub_email_phone(self, text: str) -> str:
        result = text
        if match := _EMAIL.search(result):
            self.contacts.setdefault("email", match[0])
            result = _EMAIL.sub(PLACEHOLDER_CONTACT, result)
        numbers: list[str] = []  # certificate and patent numbers are not phone numbers
        for start, end in reversed(reference_spans(result)):
            numbers.insert(0, result[start:end])
            result = f"{result[:start]}\x00{result[end:]}"
        result, count = _sub_outside_urls(_PHONE, result, PLACEHOLDER_CONTACT)
        if count and "phone_number" not in self.contacts:
            if match := _search_outside_urls(_PHONE, blank_references(text)):
                self.contacts.setdefault("phone_number", match[0])
        restored = iter(numbers)
        return re.sub("\x00", lambda _: next(restored), result)

    def _fragment(
        self, fragment: str, *, allow_split: bool = True, contact_heading: bool = False, header_line: bool = False,
    ) -> tuple[str, bool]:
        """A line or part of one: the scrubbed text, and whether it was a contact or address field."""
        had_hard_pii = PLACEHOLDER_HARD_PII in fragment
        probe = _strip_markers(fragment)
        if not probe:
            return fragment, False
        if self._labelled_contact(_clean_contact_probe(probe)):
            return _scrubbed_line(had_hard_pii), True

        heading = resume_heading(fragment)
        marker_heading = None if heading is not None or not had_hard_pii else resume_heading(probe)
        if (found := heading or marker_heading) is not None:
            inline = found["inline"]
            if _strip_markers(inline) and len(inline) < len(fragment):
                prefix = f"{found['label']}: "
                if heading is not None and fragment.endswith(inline):
                    prefix = fragment[: len(fragment) - len(inline)]
                return self._after_heading(
                    fragment, found, prefix, keeps_marker=marker_heading is not None, allow_split=allow_split,
                    contact_heading=contact_heading, header_line=header_line,
                )

        working = self._scrub_email_phone(fragment)
        probe = _clean_contact_probe(_strip_markers(working))
        if not _strip_markers(working):
            return _scrubbed_line(had_hard_pii), False
        if not probe:
            return (_scrubbed_line(had_hard_pii), False) if working != fragment else (fragment, False)
        if self._address(probe, contact_heading=contact_heading, header_line=header_line):
            return _scrubbed_line(had_hard_pii), True
        if allow_split and _is_split(working):
            return self._segments(fragment, working, contact_heading=contact_heading, header_line=header_line)
        return working, False

    def _labelled_contact(self, probe: str) -> bool:
        """A "Phone: ..." line: record the value."""
        match = _CONTACT_LINE.fullmatch(probe) if probe else None
        if match is None or _not_a_number(match):
            return False
        field = _contact_field(match)
        self._record(field, _clean_contact_probe(match["value"]))
        self.in_address_block = field in _ADDRESS_FIELDS
        return True

    def _after_heading(
        self, fragment: str, heading: re.Match[str], prefix: str, *, keeps_marker: bool, allow_split: bool,
        contact_heading: bool, header_line: bool,
    ) -> tuple[str, bool]:
        """Scrub the text after a heading on the same line, and keep the heading."""
        inline = heading["inline"]
        scrubbed, matched_address = self._fragment(
            inline,
            allow_split=allow_split,
            contact_heading=contact_heading or heading["label"].lower() in _CONTACT_HEADINGS,
            header_line=header_line,
        )
        if scrubbed == inline and not matched_address:
            return fragment, False
        had_hard_pii = PLACEHOLDER_HARD_PII in fragment
        if not _strip_leading_separators(_strip_markers(scrubbed)):
            return _scrubbed_line(had_hard_pii), matched_address
        marker = f"{PLACEHOLDER_HARD_PII} " if keeps_marker and PLACEHOLDER_HARD_PII not in scrubbed else ""
        return f"{marker}{prefix}{scrubbed}", matched_address

    def _address(self, probe: str, *, contact_heading: bool, header_line: bool) -> bool:
        """A street, unit or locality line; where an address is expected, a bare place too."""
        if street := _STREET_LINE.fullmatch(probe):
            self.contacts.setdefault("address", street[0].strip())
            self.in_address_block = True
            return True
        unit = _UNIT_LINE.fullmatch(probe)
        if unit is not None and (self.in_address_block or any(ch.isdigit() for ch in unit["unit"])):
            self.contacts.setdefault("apartment", unit["unit"])
            self.in_address_block = True
            return True
        if self._apply_locality(probe):
            self.in_address_block = True
            return True
        expected = self.in_address_block or contact_heading
        if (expected or header_line) and (city_region := _CITY_REGION_LINE.fullmatch(probe)):
            for field in ("city", "province", "country"):
                if city_region[field] is not None:
                    self.contacts.setdefault(field, city_region[field])
            return True
        if not expected:
            return False
        if postal := _POSTAL_ONLY_LINE.fullmatch(probe):
            self.contacts.setdefault("postal_code", postal["postal"])
            return True
        if country := recognize_country_name(probe):
            self.contacts.setdefault("country", country)
            return True
        return False

    def _apply_locality(self, line: str) -> bool:
        match = _LOCALITY_LINE.fullmatch(line.strip())
        if match is None or (
            self.contacts.get("address") is None
            and not match["province"]
            and not match["country"]
            and match["postal"][0].isdigit()
        ):
            return False
        for field, group in (
            ("city", "city"), ("province", "province"), ("postal_code", "postal"), ("country", "country"),
        ):
            if match[group] is not None:
                self.contacts.setdefault(field, match[group])
        return True

    def _segments(
        self, fragment: str, working: str, *, contact_heading: bool, header_line: bool,
    ) -> tuple[str, bool]:
        """Scrub each ``|`` or ``·`` separated part of a line on its own."""
        had_hard_pii = PLACEHOLDER_HARD_PII in fragment
        rebuilt: list[str] = []
        changed = working != fragment
        any_address = False
        for index, part in enumerate(re.split(r"([|;·•])", working)):
            if index % 2 == 1 or not part.strip():
                rebuilt.append(part)
                continue
            clean, address = self._fragment(
                part.strip(), allow_split=False, contact_heading=contact_heading, header_line=header_line,
            )
            any_address = any_address or address
            if clean != part.strip():
                changed = True
                part = f"{part[: len(part) - len(part.lstrip())]}{clean}{part[len(part.rstrip()) :]}"
            rebuilt.append(part)
        if not changed:
            return working, False
        joined = "".join(rebuilt)
        if not _strip_leading_separators(_strip_markers(joined)):
            return _scrubbed_line(had_hard_pii), any_address
        return joined, any_address

    def extraction(self, text: str, flags: tuple[str, ...]) -> LocalPIIExtraction:
        """The recorded details as profile fields; a street line also gives its number, unit and locality."""
        contacts = self.contacts
        address = contacts.get("address")
        parts_of_address = _STREET_LINE.fullmatch(address) if address else None
        location = contacts.get("location")
        if not location and parts_of_address is not None:
            location = parts_of_address["locality"]
        if location and not self._apply_locality(location):
            parts = [part.strip() for part in location.split(",")]
            if len(parts) >= 2:
                contacts.setdefault("city", parts[0])
                contacts.setdefault("province", parts[1])
                if len(parts) == 3:
                    contacts.setdefault("country", parts[2])
        number = contacts.get("street_number", parts_of_address["number"] if parts_of_address else "")
        name = contacts.get("street_name", parts_of_address["street"] if parts_of_address else None)
        return LocalPIIExtraction(
            email=contacts.get("email"),
            phone_number=contacts.get("phone_number"),
            street=" ".join(part for part in (number, name) if part) or address,
            unit=contacts.get("apartment", parts_of_address["unit"] if parts_of_address else None),
            city=contacts.get("city"),
            region=contacts.get("province"),
            postal_code=contacts.get("postal_code"),
            country=contacts.get("country"),
            llm_safe_text=text,
            sensitivity_flags=flags,
        )


def _extract_and_scrub_local_pii(decoded_text: str, *, allow_header_location: bool) -> LocalPIIExtraction:
    text, flags = redact_hard_pii(decoded_text)
    scrubber = _ContactScrubber(text.splitlines(keepends=True), allow_header_location=allow_header_location)
    return scrubber.extraction(scrubber.scrub(), flags)


def extract_and_scrub_local_pii(decoded_text: str) -> LocalPIIExtraction:
    return _extract_and_scrub_local_pii(decoded_text, allow_header_location=True)


@overload
def sanitize_redacted_values(value: dict[str, object]) -> dict[str, object]: ...


@overload
def sanitize_redacted_values(value: str) -> str | None: ...


@overload
def sanitize_redacted_values(value: object) -> object: ...


def sanitize_redacted_values(value: object) -> object:
    """Clean wire data recursively while retaining input nulls and empty collections."""
    if isinstance(value, str):
        clean = _extract_and_scrub_local_pii(value, allow_header_location=False).llm_safe_text
        clean = strip_placeholders(clean).strip()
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
