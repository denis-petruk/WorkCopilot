"""Send only work lines to the résumé extraction request; code reads the rest and puts the facts back.

The name, contact details and links are read by code. A name that nothing confirms is "not certain": the owner is
asked, and until then nothing is sent.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import chain

import pycountry

from job_automation.candidate.domain.contact_block import ROLE, Private, classify, private_values, releasable
from job_automation.candidate.domain.intake import ExtractedResume
from job_automation.candidate.domain.models import Candidate, Link, PersonalInfo, plausible_person_name
from job_automation.candidate.domain.privacy import (
    PLACEHOLDER_HARD_PII,
    LocalPIIExtraction,
    recognize_country_name,
    redact_hard_pii,
    resume_heading,
    split_private_blocks,
    trim_url_punctuation,
    url_spans,
)
from job_automation.shared.egress import EMAIL, Identifiers, bare_link, fold_accents, mask
from job_automation.shared.errors import OwnerNameRequiredError

# A scheme-less domain in the header. Lowercase ending only, so "Node.js" and "ASP.NET" stay prose.
_SITE = re.compile(r"(?:[\w-]+\.)+(?:com|net|org|io|dev|me|ai|co|app|ca|xyz|tech|info|site|page|blog|us|uk)(?:/\S*)?$")
_PROFILE = re.compile(r"(?:linkedin\.com/in|github\.com|gitlab\.com)/[^/?#]+$", re.IGNORECASE)
_PROFILE_HOST = re.compile(r"(?:^|\.)(?:linkedin|github|gitlab)\.com(?:/|$)", re.IGNORECASE)
_PARTICLES = frozenset({"van", "von", "de", "del", "da", "der", "den", "la", "le", "bin", "al"})
_NAME_PREFIX = re.compile(r"^(?:curriculum vitae|résumé|resume|cv|(?:full )?name|фио|аты-жөні)\s*[-–—:|]\s*", re.I)
_CANDIDATE = re.compile(r"^\W*(?:candidate|applicant|кандидат)(?:['’]?s? name)?\s*[-–—:|]\s*(?=\S)", re.IGNORECASE)
_NAME_END = re.compile(r"[|·•,;]|\s[-–—]\s|\s{3,}|\t")
_NOT_A_NAME = frozenset({
    "analyst", "architect", "cloud", "consultant", "consulting", "contact", "curriculum", "data", "designer",
    "developer", "education", "engineer", "engineering", "experience", "group", "inc", "intern", "junior", "labs",
    "lead", "llc", "ltd", "manager", "page", "profile", "projects", "resume", "résumé", "scientist", "senior",
    "skills", "software", "solutions", "student", "studio", "summary", "systems", "technologies", "university",
    "college", "vitae", "analytics", "digital", "foundation", "holdings", "marketing", "media", "park", "partners",
    "portfolio", "services", "tech", "tools",
})  # fmt: skip
_HEADER_LINES = 8
_SEGMENTS = re.compile(r"[|·•;]")
_LABELLED = re.compile(
    r"^(?P<label>address|location|city|province|state|country|postal code|zip(?: code)?)\s*[:\-–]\s*(?P<value>.+)$|"
    r"^(?:(?:street|mailing|home) )?(?:address|adresse|anschrift|адрес|мекенжай)\s*[:\-–]\s*(?P<street>.+)$",
    re.IGNORECASE,
)
_PLACE_LINE = re.compile(  # "City, ST", "City ST A1A 1A1", "City, ST 12345, Country"
    r"(?:^|,)\s*(?P<city>[^\W\d_]+(?:[ .’'-]+[^\W\d_]+)*)\s*,?\s+(?P<region>[A-Z]{2})\b"
    r"(?:[ ,]+(?P<postal>[A-Z]\d[A-Z][ -]?\d[A-Z]\d|\d{5}(?:-\d{4})?))?(?:[ ,]+(?P<country>[A-Za-z ]+))?$"
)
_POSTAL_LINE = re.compile(r"[A-Z]\d[A-Z][ -]?\d[A-Z]\d")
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
    releasable: tuple[str, ...]  # of those, the ones the owner may let go

    @property
    def approved(self) -> str:
        """What the owner let go, links put back: the only résumé text that code may copy into the profile."""
        text = self.text
        for token, url in self.urls:
            text = text.replace(token, url)
        return text


_MARKUP = re.compile(r"^(?:[-•*#_\s]|contact\s*:)+|[*_\s,]+$", re.IGNORECASE)


def _region_country(region: str) -> str | None:
    for code, country in (("CA", "Canada"), ("US", "United States")):
        if pycountry.subdivisions.get(code=f"{code}-{region.upper()}"):  # type: ignore[no-untyped-call]  # untyped
            return country
    return None


_LABEL_KEYS = {"city": "city", "province": "region", "state": "region", "country": "country"}
_LABEL_KEYS |= dict.fromkeys(("postal code", "zip", "zip code"), "postal_code")


def _segment_facts(segment: str) -> dict[str, str]:
    """What one piece of a withheld line says about where the owner lives."""
    text = _MARKUP.sub("", segment)
    if "@" in text or "://" in text:
        return {}
    if labelled := _LABELLED.match(text):
        text = (labelled["value"] or labelled["street"]).strip()
        if key := _LABEL_KEYS.get((labelled["label"] or "").lower()):
            return {key: text}
    if match := _PLACE_LINE.search(text):
        country = recognize_country_name(match["country"]) if match["country"] else None
        parts = {"city": match["city"], "region": match["region"], "postal_code": match["postal"], "country": country}
        return {key: value for key, value in parts.items() if value}
    if code := _POSTAL_LINE.fullmatch(text):
        return {"postal_code": code[0]}
    if town := _TOWN.search(text):
        return {"city": town[1]}
    country = recognize_country_name(text.rsplit(",", 1)[-1])
    return {"country": country} if country else {}


def _place(withheld: tuple[str, ...]) -> dict[str, str]:
    """City, region, postal code and country from the withheld lines; the first one stated wins."""
    found: dict[str, str] = {}
    for line in withheld:
        for segment in _SEGMENTS.split(line):
            for key, value in _segment_facts(segment).items():
                found.setdefault(key, value)
    if "country" in found:
        found["country"] = recognize_country_name(found["country"]) or found["country"]
    elif country := _region_country(found.get("region", "")):
        found["country"] = country
    return found


def _contacts(held: Private, withheld: tuple[str, ...]) -> LocalPIIExtraction:
    street, unit = None, None
    for part in (part for line in withheld for part in line.split(",")):
        if match := _UNIT.match(_MARKUP.sub("", part)):
            unit = match[1]
    if held.streets:
        street = _MARKUP.sub("", held.streets[0])
        if labelled := _LABELLED.match(street):
            street = labelled["street"] or labelled["value"]
        street = street.partition(",")[0] if _PLACE_LINE.search(street) else street
        if match := _UNIT.search(street):
            street, unit = street[: match.start()], match[1]
        street = street.strip(" ,")
    place = _place(withheld)
    return LocalPIIExtraction(
        email=next((e for e in held.emails if EMAIL.fullmatch(e)), None),
        phone_number=held.phones[0].strip() if held.phones else None,
        street=street,
        unit=unit,
        city=place.get("city"),
        region=place.get("region"),
        postal_code=held.postal_codes[0] if held.postal_codes else place.get("postal_code"),
        country=place.get("country"),
    )


def _folded(text: str) -> str:
    return fold_accents(text).casefold()


def _name_words(line: str) -> tuple[str, ...] | None:
    """The words of a line that opens with a short capitalised name, else None."""
    if resume_heading(line):
        return None
    words = _NAME_END.split(_NAME_PREFIX.sub("", line).strip())[0].split()
    named = 2 <= len(words) <= 4 and words[0][0].isupper() and words[-1][0].isupper()
    if not named or any(not plausible_person_name(w) or w.casefold() in _NOT_A_NAME for w in words):
        return None
    return tuple(words)


def _titled(words: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(w.title() if w.islower() or w.isupper() else w for w in words)


def _confirmed(words: tuple[str, ...], accounts: list[str]) -> bool:
    """An email address or profile handle carries the surname, or is exactly the given name."""
    surnames = [p for word in words[1:] for p in _folded(word).split("-") if len(p) >= 3]
    given = _folded(words[0])
    return any(
        any(part in account for part in surnames) or (len(given) >= 3 and given in re.split(r"[^a-z]+", account))
        for account in accounts
    )


def _unclear(line: str, words: tuple[str, ...]) -> bool:
    """The name line holds a role too, or a lone given name after a comma ("QUILL, Ada")."""
    after = re.match(r"\s*,\s*([^\W\d_]+)\s*$", line.partition(words[-1])[2])
    return bool(ROLE.search(" ".join(words)) or (after and not after[1].isupper() and not ROLE.search(after[1])))


def _may_be_a_name(line: str) -> bool:
    """A short line of words that is no title, heading or known company word: one name, or half of one."""
    words = line.split()
    return (
        len(words) <= 6 and re.fullmatch(r"[^\W\d_][^\d@:/|]*", line) is not None
        and not resume_heading(line) and not ROLE.search(line) and not _NOT_A_NAME & {w.casefold() for w in words}
    )  # fmt: skip


def _sure_name(
    lines: list[str], labelled: list[tuple[str, ...]], sure: list[tuple[int, tuple[str, ...]]]
) -> tuple[str, ...]:
    """The one confirmed name, when the label and the lines above it raise no doubt; else empty."""
    names = {_folded(" ".join(words)) for words in (*labelled, *(words for _, words in sure))}
    if sure and len(names) == 1:
        first, words = sure[0]
        if not (_unclear(lines[first], words) or any(map(_may_be_a_name, lines[:first]))):
            return words
    return ()


def _account_names(source_text: str) -> list[str]:
    links = [bare_link(trim_url_punctuation(source_text[start:end])) for start, end in url_spans(source_text)]
    handles = [url.rpartition("/")[2] for url in links if _PROFILE.search(url)]
    return [_folded(name) for name in (*(e.partition("@")[0] for e in EMAIL.findall(source_text)), *handles)]


def find_name(source_text: str) -> tuple[tuple[str, ...], bool]:
    """The likely name and whether it is certain: an account name confirms one header line, and nothing that could be
    a name stands above it or after a "Candidate:" label."""
    accounts = _account_names(source_text)
    lines = [text for raw in source_text.splitlines() if (text := raw.strip().lstrip("#*_ ").strip("*_ "))]
    labelled = [words for line in lines if (m := _CANDIDATE.match(line)) and (words := _name_words(line[m.end():]))]
    found = [(i, words) for i, line in enumerate(lines[:_HEADER_LINES]) if (words := _name_words(line))]
    sure = [(i, words) for i, words in found if _confirmed(words, accounts)]
    if words := _sure_name(lines, labelled, sure):
        return _titled(words), True
    guess = labelled or [words for _, words in (*sure, *found)]
    return (_titled(guess[0]) if guess else ()), False


def owner_words(source_text: str, *, owner_name: str | None = None, stored: tuple[str, ...] = ()) -> tuple[str, ...]:
    """The owner's name, or ``OwnerNameRequiredError``: nothing goes to a model while the name is a guess.

    A typed or confirmed name must occur in the résumé.
    """
    typed = tuple(owner_name.split()) if owner_name else ()
    if known := typed or stored:
        if all(map(plausible_person_name, known)) and _folded(known[-1]) in _folded(source_text):
            return _titled(known)
        raise OwnerNameRequiredError
    words, certain = find_name(source_text)
    if certain:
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
    words: tuple[str, ...], local: LocalPIIExtraction, held: Private, links: tuple[str, ...]
) -> Identifiers:
    """What must not leave."""
    parts = tuple(w for w in words if w.casefold() not in _PARTICLES and len(w) > 1)
    return Identifiers(
        names=(" ".join(words), *parts),
        emails=_unique(local.email, held.emails),
        phones=_unique(local.phone_number, held.phones),
        streets=_unique(local.street, held.streets),
        postal_codes=_unique(local.postal_code, held.postal_codes),
        links=links,
        handles=held.handles,
    )


def withhold_identity(
    source_text: str, words: tuple[str, ...], *,
    private_lines: tuple[str, ...] = (), released_lines: tuple[str, ...] = (),
) -> WithheldIdentity:
    """``text`` is exactly what may be sent: work lines only, masked. Code reads everything else.

    ``private_lines`` are lines of ``text`` that the owner marked; they are removed too. ``released_lines`` are
    withheld lines that the owner lets go. One with a contact, an identifier or a name stays, whoever asks.
    """
    released = frozenset(line.strip() for line in released_lines if releasable(line, words))
    lines = classify(source_text, name=words, released=released)
    held = private_values(lines.withheld)
    blocks, dropped, _ = split_private_blocks(lines.kept, released)
    kept = "\n".join(line for line in blocks if line.strip() != PLACEHOLDER_HARD_PII)
    stated = (*lines.withheld, *lines.released)  # releasing a line to the model does not change what it says
    local = _contacts(private_values(stated), stated)
    name_parts = tuple(
        _folded(p) for w in words if w.casefold() not in _PARTICLES for p in w.split("-") if len(p) > 2
    )
    links = [*held.links, *_written_links(lines.withheld)]
    urls: dict[str, str] = {}
    sent = [
        _tokenise_links(line, name_parts, urls, links)
        for line in redact_hard_pii(kept)[0].splitlines()  # contacts are handled above
    ]
    own = tuple(dict.fromkeys(links))
    identifiers = _identifiers(words, local, held, own)
    marked = {line.strip() for line in private_lines if line.strip()}
    shown = mask("\n".join(sent), identifiers)[0].splitlines()
    removed = tuple(line for line in shown if line.strip() in marked)
    text = "\n".join(line for line in shown if line.strip() not in marked).strip("\n")
    return WithheldIdentity(
        text, local, identifiers, tuple(urls.items()), own,
        tuple(line for line in (*lines.withheld, *dropped, *removed) if line.strip()),
        (*lines.releasable, *(line for line in dropped if releasable(line, words)), *removed),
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
            # A model sometimes drops the brackets.
            return re.sub(r"\[?\bURL_(\d+)\b\]?", lambda m: urls.get(f"[URL_{m[1]}]", m[0]), value)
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
    for u in held.links:  # the text and the PDF's own annotations may both write the same address
        if bare_link(u).casefold() not in seen:
            seen.add(bare_link(u).casefold())
            found.append({"type": _link_type(u), "url": u if "://" in u else f"https://{u}"})  # a link needs a scheme
    if found:
        restored["links"] = found
    if restored == data:
        return extracted
    return ExtractedResume.model_validate(restored)
