"""Send only work lines to the résumé extraction request; code reads the rest and puts the facts back.

``privacy`` scrubs contact details wherever they are. The name is read by code or given by the owner.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, replace
from itertools import chain

import pycountry

from job_automation.candidate.domain.contact_block import Private, classify, private_values
from job_automation.candidate.domain.extraction import name_line
from job_automation.candidate.domain.intake import ExtractedResume
from job_automation.candidate.domain.models import Candidate, Link, PersonalInfo, plausible_person_name
from job_automation.candidate.domain.privacy import (
    LocalPIIExtraction,
    recognize_country_name,
    redact_hard_pii,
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
_ADDRESS_LABEL = re.compile(
    r"^\W*(?:(?:street |mailing |home )?address|adresse|anschrift|адрес|мекенжай)\s*[:\-–]\s*", re.IGNORECASE
)
_TOWN = re.compile(r"(?<![^\W\d_])г\.\s*([^\W\d_][\w-]+)")
_UNIT = re.compile(r",?\s*(?:unit|apt\.?|suite|#|кв\.?)\s*(\w+)\s*$", re.IGNORECASE)


@dataclass(frozen=True, slots=True, repr=False)
class WithheldIdentity:
    text: str  # safe for the model
    local: LocalPIIExtraction  # the contact facts code read itself
    identifiers: Identifiers  # for the egress guard
    urls: tuple[tuple[str, str], ...]  # (token in the text, the real URL)
    links: tuple[str, ...]  # the candidate's own profile and website links
    withheld: tuple[str, ...]  # lines that are not sent; for the owner only

    @property
    def approved(self) -> str:
        """What the owner let go, links put back: the only résumé text that code may copy into the profile."""
        text = self.text
        for token, url in self.urls:
            text = text.replace(token, url)
        return text


def _street_and_unit(line: str) -> tuple[str, str | None]:
    street, unit = _ADDRESS_LABEL.sub("", line), None
    if match := _UNIT.search(street):
        street, unit = street[: match.start()], match[1]
    return street.strip(" ,"), unit


def _country(region: str, segments: list[str]) -> str | None:
    """A country written after a comma, else the one the province or state code belongs to."""
    if named := next((n for p in segments if "," in p and (n := recognize_country_name(p.rsplit(",", 1)[1]))), None):
        return named
    for code, country in (("CA", "Canada"), ("US", "United States")):
        if region and pycountry.subdivisions.get(code=f"{code}-{region.upper()}"):  # type: ignore[no-untyped-call]  # untyped
            return country
    return None


def _with_address(local: LocalPIIExtraction, held: Private, withheld: tuple[str, ...]) -> LocalPIIExtraction:
    """What the shared scrubber did not recognise, read from the withheld lines."""
    if held.streets and not local.street:
        street, unit = _street_and_unit(held.streets[0])
        local = replace(local, street=street, unit=local.unit or unit)
    segments = [part.strip(" \t#*_") for line in withheld for part in _SEGMENTS.split(line) if "@" not in part]
    if not local.city and (town := next((m[1] for p in segments if (m := _TOWN.search(p))), None)):
        local = replace(local, city=town)
    if held.postal_codes and not local.postal_code:
        local = replace(local, postal_code=held.postal_codes[0])  # a city beside it is a guess: the owner is asked
    if not local.phone_number and held.phones:
        local = replace(local, phone_number=held.phones[0].strip())
    if not local.country:
        local = replace(local, country=_country(local.region or "", segments))
    return local


def _folded(text: str) -> str:
    return fold_accents(text).casefold()


def _account_names(source_text: str, local: LocalPIIExtraction) -> str:
    """The email name and the profile handles, folded."""
    names = [(local.email or "").partition("@")[0]]
    for start, end in url_spans(source_text):
        url = bare_link(trim_url_punctuation(source_text[start:end]))
        if _PROFILE.search(url):
            names.append(url.rpartition("/")[2])
    return " ".join(map(_folded, names))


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
        account = _account_names(source_text, local)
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


def _tokenise_links(line: str, name_parts: tuple[str, ...], urls: dict[str, str], links: list[str]) -> str:
    for start, end in reversed(url_spans(line)):
        url = trim_url_punctuation(line[start:end])
        bare = bare_link(url)
        explicit = url.lower().startswith(("http://", "https://", "www.")) or bool(_PROFILE_HOST.search(bare))
        if not explicit and not (any(part in _folded(bare) for part in name_parts) and _SITE.match(bare)):
            continue
        token = f"[URL_{len(urls) + 1}]"
        urls[token] = url
        line = line[:start] + token + line[start + len(url):]
        if _PROFILE.search(bare):
            links.append(url)
    return line


def _written_links(lines: tuple[str, ...]) -> Iterator[str]:
    """Links on the withheld lines: the candidate's own profile and website addresses."""
    for line in lines:
        for start, end in url_spans(line):
            url = trim_url_punctuation(line[start:end])
            bare = bare_link(url)
            explicit = url.lower().startswith(("http://", "https://", "www."))
            if explicit or _PROFILE_HOST.search(bare) or _SITE.match(bare):
                yield url


def _unique(first: str | None, *more: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(filter(None, (first, *chain(*more)))))


def _identifiers(
    words: tuple[str, ...], local: LocalPIIExtraction, held: Private, freed: Private, links: tuple[str, ...]
) -> Identifiers:
    """What must not leave; names, phones, emails and postcodes stay masked even in released lines."""
    parts = tuple(w for w in words if w.casefold() not in _PARTICLES and len(w) > 1)
    return Identifiers(
        names=(" ".join(words), *parts),
        emails=_unique(local.email, held.emails, freed.emails),
        phones=_unique(local.phone_number, held.phones, freed.phones),
        streets=_unique(local.street, held.streets),
        postal_codes=_unique(local.postal_code, held.postal_codes, freed.postal_codes),
        links=links,
        handles=(*held.handles, *freed.handles),
    )


def withhold_identity(
    source_text: str, local: LocalPIIExtraction, words: tuple[str, ...], *,
    private_lines: tuple[str, ...] = (), released_lines: tuple[str, ...] = (),
) -> WithheldIdentity:
    """``text`` is exactly what may be sent: work lines only, masked. Code reads everything else.

    ``private_lines`` are lines of ``text`` that the owner marked; they are removed too. ``released_lines`` are
    withheld lines that the owner lets go; names, phones, emails, postcodes and ID numbers in them stay masked.
    """
    released = frozenset(line.strip() for line in released_lines if line.strip())
    lines = classify(source_text, name=words, released=released)
    held = private_values(lines.withheld)
    freed = private_values(lines.released)
    phone = local.phone_number
    if phone and not any(phone in line for line in lines.withheld):  # a certificate number the scrubber misread
        local = replace(local, phone_number=None)
    local = _with_address(local, held, lines.withheld)
    name_parts = tuple(
        _folded(p) for w in words if w.casefold() not in _PARTICLES for p in w.split("-") if len(p) > 2
    )
    links = [*held.links, *_written_links(lines.withheld)]
    urls: dict[str, str] = {}
    sent = [
        _tokenise_links(line, name_parts, urls, links)
        for line in redact_hard_pii("\n".join(lines.kept))[0].splitlines()  # contacts are handled above
    ]
    own = tuple(dict.fromkeys(links))
    identifiers = _identifiers(words, local, held, freed, own)
    marked = {line.strip() for line in private_lines if line.strip()}
    shown = mask("\n".join(sent), identifiers)[0].splitlines()
    removed = tuple(line for line in shown if line.strip() in marked)
    text = "\n".join(line for line in shown if line.strip() not in marked).strip("\n")
    return WithheldIdentity(
        text, local, identifiers, tuple(urls.items()), own,
        tuple(line for line in (*lines.withheld, *removed) if line.strip()),
    )


def _full_names(info: PersonalInfo, given: tuple[str, ...]) -> tuple[str, ...]:
    fulls = tuple(f"{g} {info.last_name}" for g in given if info.last_name)
    if info.first_name and info.middle_name and info.last_name:
        fulls += (f"{info.first_name} {info.middle_name} {info.last_name}",)
    return fulls


def _own_links(candidate: Candidate, given: tuple[str, ...]) -> list[Link]:
    """The profile's links, and the project links that carry the owner's name or handle.

    A project link to someone else's repository would mask that owner's name everywhere.
    """
    personal = [_folded(n) for n in (*given, candidate.personal_info.last_name or "") if len(n) > 2]
    personal += [_folded(bare_link(link.url).rpartition("/")[2]) for link in candidate.links]
    return [
        *candidate.links,
        *(
            link for project in candidate.projects for link in project.links
            if any(part and part in _folded(link.url) for part in personal)
        ),
    ]


def candidate_identifiers(candidate: Candidate) -> Identifiers:
    """Everything the stored profile knows that identifies the candidate."""
    info = candidate.personal_info
    given = tuple(n for n in (info.preferred_name, info.first_name) if n)
    where = info.location
    return Identifiers(
        names=(*_full_names(info, given), *given, *(n for n in (info.middle_name, info.last_name) if n)),
        emails=(info.email,) if info.email else (),
        phones=(info.phone_number,) if info.phone_number else (),
        streets=(where.street,) if where and where.street else (),
        postal_codes=(where.postal_code,) if where and where.postal_code else (),
        links=tuple(link.url for link in _own_links(candidate, given)),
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
