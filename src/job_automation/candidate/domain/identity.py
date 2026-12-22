"""Keep the contact header out of the résumé extraction request; code reads it and puts the facts back.

``privacy`` scrubs contact details wherever they are. The name is read by code or given by the owner.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

import pycountry

from job_automation.candidate.domain.extraction import name_line
from job_automation.candidate.domain.intake import ExtractedResume
from job_automation.candidate.domain.models import Candidate, plausible_person_name
from job_automation.candidate.domain.privacy import (
    HEADING_KEYS,
    LocalPIIExtraction,
    recognize_country_name,
    resume_heading,
    trim_url_punctuation,
    url_spans,
)
from job_automation.shared.egress import Identifiers, bare_link, fold_accents, mask
from job_automation.shared.errors import OwnerNameRequiredError

# A scheme-less domain in the header. Lowercase ending only, so "Node.js" and "ASP.NET" stay prose.
_SITE = re.compile(r"(?:[\w-]+\.)+(?:com|net|org|io|dev|me|ai|co|app|ca|xyz|tech|info|site|page|blog|us|uk)(?:/\S*)?$")
_PROFILE = re.compile(r"(?:linkedin\.com/in|github\.com|gitlab\.com)/[^/?#]+$", re.IGNORECASE)
_PROFILE_HOST = re.compile(r"(?:^|\.)(?:linkedin|github|gitlab)\.com(?:/|$)", re.IGNORECASE)
_PARTICLES = frozenset({"van", "von", "de", "del", "da", "der", "den", "la", "le", "bin", "al"})


_SEGMENTS = re.compile(r"[|·•;]")
_STREET = re.compile(
    r"^\W*(?:(?:street |mailing |home )?address\s*:\s*)?(?!\d+\+?\s+[Yy]ears)"
    r"(?P<street>\d+[A-Za-z]?(?:-\d+)?\s+[A-ZÀ-Þ][\w.'’-]*(?:\s+(?:[A-ZÀ-Þ][\w.'’-]*|de|du|des|la|le|of|the))*)"
    r"\s*(?:,\s*(?:[Uu]nit|[Aa]pt\.?|[Ss]uite|#)\s*(?P<unit>[\w-]+))?\s*(?=,|$)"
)
_CONTACT_SECTIONS = frozenset({"contact", "contact information", "contact & profile", "links"})
_OPENERS = frozenset({"summary", "professional summary", "profile", "about me", "objective"})
_HEADER_LINES = 12  # a longer block before the first known heading is not a contact header


@dataclass(frozen=True, slots=True, repr=False)
class WithheldIdentity:
    text: str  # safe for the model
    local: LocalPIIExtraction  # the contact facts code read itself
    identifiers: Identifiers  # for the egress guard
    urls: tuple[tuple[str, str], ...]  # (token in the text, the real URL)
    links: tuple[str, ...]  # the candidate's own profile and website links


def _split(text: str) -> tuple[list[tuple[bool, str]], bool]:
    """Every line marked private (the header and contact sections) or not, and whether a header could be bounded."""
    lines: list[tuple[bool, str]] = []
    private, bounded, header = True, False, 0
    for line in text.splitlines():
        if heading := resume_heading(line):
            label = " ".join(heading["label"].lower().split())
            if label in _CONTACT_SECTIONS:
                private = True
            elif label in _OPENERS or not heading["inline"].strip() or HEADING_KEYS.get(label) == "experience":
                private, bounded = False, bounded or header <= _HEADER_LINES
        header += bool(private and not bounded and line.strip())
        lines.append((private, line))
    return lines, bounded


def _prose(line: str) -> bool:
    """A summary sentence written above the first heading, as opposed to a contact or address line."""
    return len(line.split()) >= 8 and line.rstrip().endswith(".") and not _STREET.match(line)


def _with_address(local: LocalPIIExtraction, header: list[str]) -> LocalPIIExtraction:
    """The street, unit and country the shared scrubber does not recognise, read from the header."""
    segments = [part.strip(" \t#*_") for line in header for part in _SEGMENTS.split(line)]
    found = next((m for part in segments if (m := _STREET.match(part))), None)
    if found and not local.street:
        local = replace(local, street=found["street"], unit=local.unit or found["unit"])
    if not local.country:
        named = next((n for p in segments if "," in p and (n := recognize_country_name(p.rsplit(",", 1)[1]))), None)
        region = (local.region or "").upper()
        for code, country in (("CA", "Canada"), ("US", "United States")):
            found_region = pycountry.subdivisions.get(code=f"{code}-{region}")  # type: ignore[no-untyped-call]  # untyped
            if not named and region and found_region:
                named = country
        local = replace(local, country=named)
    return local


def _folded(text: str) -> str:
    return fold_accents(text).casefold()


def owner_words(
    source_text: str, local: LocalPIIExtraction, *, owner_name: str | None = None, stored: tuple[str, ...] = (),
) -> tuple[str, ...]:
    """The owner's name, or ``OwnerNameRequiredError``: nothing goes to a model while the name is a guess.

    A typed or confirmed name must occur in the résumé. Otherwise the first line must be a plain capitalised name
    (no all caps, no accents) that the email address or a profile handle confirms.
    """
    typed = tuple(owner_name.split()) if owner_name else ()
    if known := typed or stored:
        if all(map(plausible_person_name, known)) and _folded(known[-1]) in _folded(source_text):
            return tuple(w.title() if w.islower() or w.isupper() else w for w in known)
        raise OwnerNameRequiredError
    words = name_line(source_text)
    if words and all(w.isascii() and not (len(w) > 1 and w.isupper()) for w in words):
        account = _folded((local.email or "").partition("@")[0])
        for start, end in url_spans(source_text):
            url = bare_link(trim_url_punctuation(source_text[start:end]))
            if _PROFILE.search(url):
                account += " " + _folded(url.rpartition("/")[2])
        if any(len(part) >= 3 and _folded(part) in account for word in words for part in word.split("-")):
            return words
    raise OwnerNameRequiredError


def name_fields(words: tuple[str, ...]) -> dict[str, str | None]:
    """First, middle and last name; a particle ("van", "de") starts the last name."""
    last = next((i for i in range(1, len(words)) if words[i].casefold() in _PARTICLES), len(words) - 1)
    return {
        "first_name": words[0],
        "middle_name": " ".join(words[1:last]) or None,
        "last_name": " ".join(words[last:]) if len(words) > 1 else None,
    }


def withhold_identity(source_text: str, local: LocalPIIExtraction, words: tuple[str, ...]) -> WithheldIdentity:
    """The request holds no contact header: code reads it. Name and links elsewhere are masked too."""
    lines, bounded = _split(local.llm_safe_text)
    name_parts = tuple(
        _folded(p) for w in words if w.casefold() not in _PARTICLES for p in w.split("-") if len(p) > 2
    )
    source_lines, _ = _split(source_text)
    header = [line for private, line in source_lines if private] if bounded else source_text.splitlines()[:8]
    local = _with_address(local, header)

    urls: dict[str, str] = {}
    links: list[str] = []
    sent: list[str] = []
    for index, (private, line) in enumerate(lines):
        in_header = private if bounded else index < 8
        for start, end in reversed(url_spans(line)):
            url = trim_url_punctuation(line[start:end])
            bare = bare_link(url)
            explicit = url.lower().startswith(("http://", "https://", "www.")) or bool(_PROFILE_HOST.search(bare))
            personal = in_header or any(part in _folded(bare) for part in name_parts)
            if not explicit and not (personal and _SITE.match(bare)):
                continue
            token = f"[URL_{len(urls) + 1}]"
            urls[token] = url
            line = line[:start] + token + line[start + len(url):]
            if in_header or _PROFILE.search(bare):
                links.insert(0, url)
        if (not (private and bounded) or _prose(line)) and (bounded or not _STREET.match(line)):
            sent.append(line)
    own = tuple(dict.fromkeys(links))
    parts = tuple(w for w in words if w.casefold() not in _PARTICLES and len(w) > 1)
    names = (" ".join(words), *parts)
    identifiers = Identifiers(
        names=names,
        emails=(local.email,) if local.email else (),
        phones=(local.phone_number,) if local.phone_number else (),
        streets=(local.street,) if local.street else (),
        postal_codes=(local.postal_code,) if local.postal_code else (),
        links=own,
    )
    return WithheldIdentity(mask("\n".join(sent), identifiers)[0], local, identifiers, tuple(urls.items()), own)


def candidate_identifiers(candidate: Candidate) -> Identifiers:
    """Everything the stored profile knows that identifies the candidate."""
    info = candidate.personal_info
    given = tuple(n for n in (info.preferred_name, info.first_name) if n)
    fulls = tuple(f"{g} {info.last_name}" for g in given if info.last_name)
    if info.first_name and info.middle_name and info.last_name:
        fulls += (f"{info.first_name} {info.middle_name} {info.last_name}",)
    where = info.location
    # A project link to someone else's repository would mask that owner's name everywhere; keep only personal ones.
    personal = [_folded(n) for n in (*given, info.last_name or "") if len(n) > 2]
    personal += [_folded(bare_link(link.url).rpartition("/")[2]) for link in candidate.links]
    links = [*candidate.links]
    links += [
        link for project in candidate.projects for link in project.links
        if any(part and part in _folded(link.url) for part in personal)
    ]
    return Identifiers(
        names=(*fulls, *given, *(n for n in (info.middle_name, info.last_name) if n)),
        emails=(info.email,) if info.email else (),
        phones=(info.phone_number,) if info.phone_number else (),
        streets=(where.street,) if where and where.street else (),
        postal_codes=(where.postal_code,) if where and where.postal_code else (),
        links=tuple(link.url for link in links),
    )


def _link_type(url: str) -> str:
    host = bare_link(url).casefold().partition("/")[0]
    return "LinkedIn" if host.endswith("linkedin.com") else "GitHub" if host.endswith("github.com") else "Website"


def restore_links(extracted: ExtractedResume, held: WithheldIdentity) -> ExtractedResume:
    """Swap the tokens back for the real URLs and add the profile links the model was not shown."""
    urls = dict(held.urls)

    def back(value: object) -> object:
        if isinstance(value, str):
            return re.sub(r"\[URL_\d+\]", lambda m: urls.get(m[0], m[0]), value)
        if isinstance(value, list):
            return [back(item) for item in value]
        if isinstance(value, dict):
            return {k: back(v) for k, v in value.items()}
        return value

    data = extracted.model_dump(exclude_unset=True)
    restored = {key: back(value) for key, value in data.items()}
    listed = restored.get("links")
    found = list(listed) if isinstance(listed, list) else []
    seen = {bare_link(str(link.get("url", ""))).casefold() for link in found if isinstance(link, dict)}
    found += [
        {"type": _link_type(u), "url": u if "://" in u else f"https://{u}"}  # a stored link needs a scheme
        for u in held.links if bare_link(u).casefold() not in seen
    ]
    if found:
        restored["links"] = found
    if restored == data:
        return extracted
    result = ExtractedResume.model_validate(restored)
    if extracted.role_evidence_only:
        result.mark_role_evidence_only()
    return result
