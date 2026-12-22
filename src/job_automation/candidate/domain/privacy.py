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
    if any(
        not match.group().isdigit()
        or _numeric_identifier_is_sensitive(view, match.start(), match.end())
        for match in _URL_LONG_NUMERIC.finditer(view)
    ):
        return True
    return any(
        not match.group().isdigit()
        or _numeric_identifier_is_sensitive(view, match.start(), match.end())
        for match in _PHONE.finditer(view)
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


def redact_hard_pii(text: str) -> tuple[str, tuple[str, ...]]:
    kept: list[str] = []
    private = False
    flags: list[str] = []
    uncertain = False
    lines = text.splitlines(keepends=True)
    index = 0
    while index < len(lines):
        line = lines[index]
        stripped_line = line.strip()
        heading = stripped_line.strip(" \t#*•-—–:|")
        label_text = stripped_line.lstrip(" \t#*•-—–:|")
        if resume_heading(line) is not None:
            private = False
        decoded_label = label_text
        for start, end in reversed(url_spans(label_text)):
            token = label_text[start:end]
            while (unquoted := unquote_plus(token)) != token:
                token = unquoted
            decoded_label = decoded_label[:start] + token + decoded_label[end:]
        match = _PRIVATE_LABEL.search(decoded_label)
        source_text = decoded_label
        anchor_offset = 0
        absorbed_lines = 0
        if match is None and label_text:
            lookahead_anchor = label_text[-64:]
            anchor_offset = len(label_text) - len(lookahead_anchor)
            segments = [lookahead_anchor]
            for offset, next_line in enumerate(lines[index + 1 : index + 3], start=1):
                stripped = next_line.strip()
                if not stripped or resume_heading(next_line) is not None:
                    break
                segments.append(stripped)
                joined = " ".join(segments)
                wrapped = _PRIVATE_LABEL.search(joined)
                if wrapped is not None and wrapped.start() < len(lookahead_anchor) < wrapped.end():
                    match = wrapped
                    source_text = joined
                    absorbed_lines = offset
                    break
        if match is not None:
            if not private:
                kept.append(PLACEHOLDER_HARD_PII + "\n")
            matches = list(_PRIVATE_LABEL.finditer(source_text)) if absorbed_lines == 0 else [match]
            starts_at_line_start = anchor_offset == 0 and match.start() == 0
            private = (
                private
                or starts_at_line_start
                or any(
                    not (tail := source_text[item.end():].lstrip()).rstrip(" \t>\"')]}.,;:/=")
                    or tail.startswith((":", "#", "|"))
                    for item in matches
                )
            )
        elif not private:
            kept.append(line)
        elif heading:
            uncertain = True
        index += 1 + absorbed_lines
    value, url_redacted = _scrub_url_identifiers("".join(kept))
    for pattern in _HARD_PII_PATTERNS:
        value = pattern.sub(PLACEHOLDER_HARD_PII, value)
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


def _extract_and_scrub_local_pii(
    decoded_text: str, *, allow_header_location: bool,
) -> LocalPIIExtraction:
    text, flags = redact_hard_pii(decoded_text)
    contacts: dict[str, str] = {}

    def apply_locality(line: str) -> bool:
        match = _LOCALITY_LINE.fullmatch(line.strip())
        if match is None or (
            contacts.get("address") is None
            and not match["province"]
            and not match["country"]
            and match["postal"][0].isdigit()
        ):
            return False
        for field, group in (
            ("city", "city"), ("province", "province"), ("postal_code", "postal"), ("country", "country"),
        ):
            if match[group] is not None:
                contacts.setdefault(field, match[group])
        return True

    def record_contact(field: str, value: str) -> None:
        if PLACEHOLDER_HARD_PII in value or PLACEHOLDER_CONTACT in value:
            return
        if field in ("email", "phone_number"):
            if field == "email":
                found = _EMAIL.search(value)
            else:
                found = _search_outside_urls(_PHONE, value)
            if found:
                contacts.setdefault(field, found[0])
        else:
            contacts.setdefault(field, value)

    _leading_separators = " \t•·*-–—|:;,"

    def strip_markers(text_line: str) -> str:
        cleaned = text_line.replace(PLACEHOLDER_HARD_PII, " ").replace(PLACEHOLDER_CONTACT, " ")
        return re.sub(r"[ \t]{2,}", " ", cleaned).strip(" \t|,;·•")

    def strip_leading_separators(text_value: str) -> str:
        return text_value.lstrip(_leading_separators)

    def clean_contact_probe(text_value: str) -> str:
        cleaned = text_value.strip()
        while True:
            updated = cleaned.lstrip(_leading_separators + "_")
            for marker in ("**", "__", "*", "_"):
                if len(updated) > len(marker) * 2 and updated.startswith(marker) and updated.endswith(marker):
                    updated = updated[len(marker) : -len(marker)].strip()
            updated = updated.rstrip("*_ \t")
            if updated == cleaned:
                return updated
            cleaned = updated

    def strip_leading_markers(text_value: str) -> str:
        cleaned = text_value
        while True:
            trimmed = strip_leading_separators(cleaned)
            if trimmed.startswith(PLACEHOLDER_HARD_PII):
                cleaned = trimmed[len(PLACEHOLDER_HARD_PII) :]
            elif trimmed.startswith(PLACEHOLDER_CONTACT):
                cleaned = trimmed[len(PLACEHOLDER_CONTACT) :]
            else:
                return trimmed.rstrip(" \t|;*•·_")

    def scrub_email_phone(text_value: str) -> str:
        result = text_value
        if match := _EMAIL.search(result):
            contacts.setdefault("email", match[0])
            result = _EMAIL.sub(PLACEHOLDER_CONTACT, result)
        numbers: list[str] = []  # certificate and patent numbers are not phone numbers

        for start, end in reversed(reference_spans(result)):
            numbers.insert(0, result[start:end])
            result = f"{result[:start]}\x00{result[end:]}"
        result, count = _sub_outside_urls(_PHONE, result, PLACEHOLDER_CONTACT)
        if count and "phone_number" not in contacts:
            if match := _search_outside_urls(_PHONE, blank_references(text_value)):
                contacts.setdefault("phone_number", match[0])
        restored = iter(numbers)
        return re.sub("\x00", lambda _: next(restored), result)

    def scrubbed_line(had_hard_pii: bool) -> str:
        return f"{PLACEHOLDER_HARD_PII} {PLACEHOLDER_CONTACT}" if had_hard_pii else PLACEHOLDER_CONTACT

    in_address_block = False
    in_contact_heading = False
    in_header = allow_header_location
    header_nonempty_lines = 0

    def scrub_fragment(
        fragment: str, *, allow_split: bool = True, contact_heading: bool = False, header_line: bool = False,
    ) -> tuple[str, bool]:
        nonlocal in_address_block
        had_hard_pii = PLACEHOLDER_HARD_PII in fragment
        probe = strip_markers(fragment)
        if not probe:
            return fragment, False

        clean_probe = clean_contact_probe(probe)
        if clean_probe and (contact_match := _CONTACT_LINE.fullmatch(clean_probe)) and not _not_a_number(contact_match):
            label = contact_match["label"].lower()
            field = _CONTACT_ALIASES.get(label, label.replace(" ", "_"))
            record_contact(field, clean_contact_probe(contact_match["value"]))
            in_address_block = field in _ADDRESS_FIELDS
            return scrubbed_line(had_hard_pii), True

        embedded_heading = resume_heading(fragment)
        prefix_hard_pii = False
        if embedded_heading is not None:
            inline_source = embedded_heading["inline"]
            seg_prefix = (
                fragment[: len(fragment) - len(inline_source)]
                if fragment.endswith(inline_source)
                else f"{embedded_heading['label']}: "
            )
        elif had_hard_pii and (embedded_heading := resume_heading(probe)) is not None:
            inline_source = embedded_heading["inline"]
            seg_prefix = f"{embedded_heading['label']}: "
            prefix_hard_pii = True
        else:
            inline_source = ""
            seg_prefix = ""

        if embedded_heading is not None and strip_markers(inline_source) and len(inline_source) < len(fragment):
            inline_contact_heading = contact_heading or embedded_heading["label"].lower() in _CONTACT_HEADINGS
            scrubbed_inline, matched_addr = scrub_fragment(
                inline_source,
                allow_split=allow_split,
                contact_heading=inline_contact_heading,
                header_line=header_line,
            )
            if scrubbed_inline != inline_source or matched_addr:
                if not strip_leading_separators(strip_markers(scrubbed_inline)):
                    return scrubbed_line(had_hard_pii), matched_addr
                hard_prefix = (
                    f"{PLACEHOLDER_HARD_PII} "
                    if prefix_hard_pii and PLACEHOLDER_HARD_PII not in scrubbed_inline
                    else ""
                )
                return f"{hard_prefix}{seg_prefix}{scrubbed_inline}", matched_addr
            return fragment, False

        working = scrub_email_phone(fragment)
        probe = strip_markers(working)
        if not probe:
            return scrubbed_line(had_hard_pii), False

        clean_probe = clean_contact_probe(probe)
        if not clean_probe:
            return (scrubbed_line(had_hard_pii), False) if working != fragment else (fragment, False)

        if street := _STREET_LINE.fullmatch(clean_probe):
            contacts.setdefault("address", street[0].strip())
            in_address_block = True
            return scrubbed_line(had_hard_pii), True

        unit = _UNIT_LINE.fullmatch(clean_probe)
        if unit is not None and (in_address_block or any(ch.isdigit() for ch in unit["unit"])):
            contacts.setdefault("apartment", unit["unit"])
            in_address_block = True
            return scrubbed_line(had_hard_pii), True

        if apply_locality(clean_probe):
            in_address_block = True
            return scrubbed_line(had_hard_pii), True

        if in_address_block or contact_heading or header_line:
            if city_region := _CITY_REGION_LINE.fullmatch(clean_probe):
                contacts.setdefault("city", city_region["city"])
                contacts.setdefault("province", city_region["province"])
                if city_region["country"] is not None:
                    contacts.setdefault("country", city_region["country"])
                return scrubbed_line(had_hard_pii), True
        if in_address_block or contact_heading:
            if postal := _POSTAL_ONLY_LINE.fullmatch(clean_probe):
                contacts.setdefault("postal_code", postal["postal"])
                return scrubbed_line(had_hard_pii), True
            if country_name := recognize_country_name(clean_probe):
                contacts.setdefault("country", country_name)
                return scrubbed_line(had_hard_pii), True

        if allow_split and any(sep in working for sep in ("|", ";", "·", "•")):
            parts = re.split(r"([|;·•])", working)
            rebuilt: list[str] = []
            changed = working != fragment
            any_address = False
            for idx, part in enumerate(parts):
                if idx % 2 == 1 or not part.strip():
                    rebuilt.append(part)
                    continue
                seg_clean, seg_addr = scrub_fragment(
                    part.strip(), allow_split=False, contact_heading=contact_heading, header_line=header_line,
                )
                any_address = any_address or seg_addr
                if seg_clean != part.strip():
                    changed = True
                    lead = part[: len(part) - len(part.lstrip())]
                    trail = part[len(part.rstrip()) :]
                    rebuilt.append(f"{lead}{seg_clean}{trail}")
                else:
                    rebuilt.append(part)
            if changed:
                joined = "".join(rebuilt)
                if not strip_leading_separators(strip_markers(joined)):
                    return scrubbed_line(had_hard_pii), any_address
                return joined, any_address

        return working, False

    raw_lines = text.splitlines(keepends=True)
    processed: list[str] = []
    index = 0
    while index < len(raw_lines):
        line = raw_lines[index]
        ending = _line_ending(line)
        body = line[:len(line) - len(ending)]
        if not body.strip():
            if contacts or in_address_block or in_contact_heading:
                in_header = False
            in_address_block = False
            in_contact_heading = False
            processed.append(line)
            index += 1
            continue
        has_hard_pii = PLACEHOLDER_HARD_PII in body
        if not strip_markers(body):
            processed.append(line)
            index += 1
            continue

        heading_match = resume_heading(body)
        if heading_match is not None:
            in_address_block = False
            is_contact_heading = heading_match["label"].lower() in _CONTACT_HEADINGS
            in_contact_heading = is_contact_heading
            if not is_contact_heading:
                in_header = False
            inline = heading_match["inline"]
            if not strip_markers(inline):
                processed.append(line)
                index += 1
                continue
            target_text = inline
            prefix = body[: len(body) - len(inline)] if body.endswith(inline) else f"{heading_match['label']}: "
        else:
            target_text = body
            prefix = ""

        if in_header:
            header_nonempty_lines += 1
        line_in_header = (
            in_header
            and header_nonempty_lines <= 8
            and (len(raw_lines) > 1 or any(sep in body for sep in ("|", ";", "·", "•")))
        )

        target_working = scrub_email_phone(target_text)
        tokens = re.split(r"([ \t]*[|;·•][ \t]*)", target_working)
        trailing_had_hard = False
        while tokens and not strip_leading_markers(tokens[-1]):
            trailing_had_hard = trailing_had_hard or (PLACEHOLDER_HARD_PII in tokens[-1])
            tokens.pop()
            if tokens:
                tokens.pop()
        trimmed_working = "".join(tokens)
        trimmed_probe = strip_leading_markers(trimmed_working)
        probe_candidates: list[tuple[str, str, str]] = []
        if trimmed_probe and _CONTACT_LINE.fullmatch(trimmed_probe) is None:
            probe_candidates.append((trimmed_probe, "", ""))
            if len(tokens) >= 3:
                tail_seg = tokens[-1]
                if tail_heading := resume_heading(tail_seg):
                    tail_seg = tail_heading["inline"]
                tail_probe = strip_leading_markers(tail_seg)
                if tail_probe and _CONTACT_LINE.fullmatch(tail_probe) is None:
                    probe_candidates.append((tail_probe, "".join(tokens[:-2]), tokens[-2]))

        if probe_candidates and index + 1 < len(raw_lines):
            next_idx = index + 1
            intervening_hard_pii = False
            while next_idx < len(raw_lines):
                next_line = raw_lines[next_idx]
                next_ending = _line_ending(next_line)
                next_body = next_line[: len(next_line) - len(next_ending)]
                if next_body.strip() and not strip_markers(next_body) and PLACEHOLDER_HARD_PII in next_body:
                    intervening_hard_pii = True
                    next_idx += 1
                    continue
                break
            if next_idx < len(raw_lines):
                next_line = raw_lines[next_idx]
                next_ending = _line_ending(next_line)
                next_body = next_line[: len(next_line) - len(next_ending)]
                next_had_hard = (
                    has_hard_pii or intervening_hard_pii or trailing_had_hard or (PLACEHOLDER_HARD_PII in next_body)
                )
                next_probe = strip_markers(next_body)
                if next_probe and resume_heading(next_body) is None:
                    matched_continuation = False
                    for cand_probe, cand_head, cand_sep in probe_candidates:
                        combined_match = _CONTACT_LINE.fullmatch(cand_probe + "\n" + next_probe)
                        if combined_match is None or _not_a_number(combined_match):
                            continue
                        label = combined_match["label"].lower()
                        field = _CONTACT_ALIASES.get(label, label.replace(" ", "_"))
                        record_contact(field, clean_contact_probe(combined_match["value"]))
                        if cand_head:
                            scrub_head, _ = scrub_fragment(cand_head, contact_heading=in_contact_heading)
                            if strip_leading_separators(strip_markers(scrub_head)):
                                tail_had_hard = (
                                    intervening_hard_pii or trailing_had_hard or (PLACEHOLDER_HARD_PII in next_body)
                                )
                                processed.append(
                                    f"{prefix}{scrub_head}{cand_sep}{scrubbed_line(tail_had_hard)}{next_ending}"
                                )
                            else:
                                all_had_hard = next_had_hard or (PLACEHOLDER_HARD_PII in scrub_head)
                                processed.append(scrubbed_line(all_had_hard) + next_ending)
                        else:
                            processed.append(scrubbed_line(next_had_hard) + next_ending)
                        in_address_block = field in _ADDRESS_FIELDS
                        index = next_idx + 1
                        matched_continuation = True
                        break
                    if matched_continuation:
                        continue

        was_in_address = in_address_block
        scrubbed_target, matched_address = scrub_fragment(
            target_text, contact_heading=in_contact_heading, header_line=line_in_header,
        )
        if not matched_address and was_in_address:
            if heading_match is None and body[0] in (" ", "\t"):
                scrubbed_target = scrubbed_line(has_hard_pii)
            else:
                in_address_block = False

        if scrubbed_target == target_text:
            processed.append(line)
        elif not strip_markers(scrubbed_target):
            processed.append(scrubbed_line(has_hard_pii or PLACEHOLDER_HARD_PII in scrubbed_target) + ending)
        else:
            processed.append(prefix + scrubbed_target + ending)
        index += 1

    text = "".join(processed)
    address = contacts.get("address")
    address_parts = _STREET_LINE.fullmatch(address) if address else None
    location = contacts.get("location")
    if not location and address_parts is not None:
        location = address_parts["locality"]
    if location and not apply_locality(location):
        parts = [part.strip() for part in location.split(",")]
        if len(parts) >= 2:
            contacts.setdefault("city", parts[0])
            contacts.setdefault("province", parts[1])
            if len(parts) == 3:
                contacts.setdefault("country", parts[2])
    street_number = contacts.get("street_number", address_parts["number"] if address_parts else "")
    street_name = contacts.get("street_name", address_parts["street"] if address_parts else None)
    street = " ".join(part for part in (street_number, street_name) if part) or address
    return LocalPIIExtraction(
        email=contacts.get("email"),
        phone_number=contacts.get("phone_number"),
        street=street,
        unit=contacts.get("apartment", address_parts["unit"] if address_parts else None),
        city=contacts.get("city"),
        region=contacts.get("province"),
        postal_code=contacts.get("postal_code"),
        country=contacts.get("country"),
        llm_safe_text=text,
        sensitivity_flags=flags,
    )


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
