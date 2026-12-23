"""Which posting is which, what a posting may not tell a model, and where the owner may work. Pure."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Protocol

import pycountry

from job_automation.jobs.domain.models import JobModel, SkipReason


def normalize_label(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _subdivisions(country: str, *kinds: str) -> tuple[tuple[str, str], ...]:
    """(code, name) of a country's ISO 3166-2 subdivisions of those kinds, ordered by name."""
    found = (item for item in pycountry.subdivisions if item.country_code == country and item.type in kinds)
    return tuple(sorted(((item.code.partition("-")[2], item.name) for item in found), key=lambda pair: pair[1]))


CA_REGIONS: Final = _subdivisions("CA", "Province", "Territory")
US_REGIONS: Final = _subdivisions("US", "State", "District")


def _region_key(value: str) -> str:
    folded = unicodedata.normalize("NFKD", value).casefold()
    return "".join(character for character in folded if character.isalnum())


def _region_table(pairs: tuple[tuple[str, str], ...]) -> dict[str, str]:
    return {_region_key(label): code for code, name in pairs for label in (code, name)}


_REGIONS = {"CA": _region_table(CA_REGIONS), "US": _region_table(US_REGIONS)}


def region_code(country_code: str, region: str) -> str | None:
    """Return the ISO 3166-2 subdivision code for a known code or name."""
    table = _REGIONS.get(country_code.upper())
    return table.get(_region_key(region)) if table is not None else None


def region_matches(country_code: str, left: str | None, right: str | None) -> bool:
    """Compare two region labels, accepting a known code and name pair."""
    if not left or not right:
        return False
    left_code = region_code(country_code, left)
    right_code = region_code(country_code, right)
    if left_code is not None and right_code is not None:
        return left_code == right_code
    return _region_key(left) == _region_key(right)


_COMPANY_SUFFIXES: Final = frozenset(
    "ab ag bv co company corp corporation gmbh inc incorporated kk limited llc llp lp ltd nv oy plc pte pty sa sas srl"
    .split()
)
_WORK_MODE: Final = re.compile(r"\b(?:fully[ -])?(?:remote|hybrid|on[ -]?site)\b", re.IGNORECASE)
_BRACKET: Final = re.compile(r"\([^()]*\)|\[[^\[\]]*\]")
_SKETCH_SIZE: Final = 256
_SHINGLE: Final = 3
_SAME_TEXT: Final = 0.8  # share of three-word runs two descriptions of one job have in common


@dataclass(frozen=True, slots=True)
class PostingPrint:
    """What a person would recognise a job by, small enough to keep: a repost gets a new board id but keeps these.

    The description is kept only as a sketch: the smallest hashes of its three-word runs.
    """

    company: str
    title: str
    sketch: tuple[int, ...]


def _sketch(text: str) -> tuple[int, ...]:
    words = re.findall(r"\w+", _WORK_MODE.sub(" ", text).casefold())
    runs = {" ".join(words[i : i + _SHINGLE]) for i in range(max(1, len(words) - _SHINGLE + 1))} if words else set()
    hashes = (int.from_bytes(hashlib.blake2b(run.encode(), digest_size=8).digest(), "big") for run in runs)
    return tuple(sorted(hashes)[:_SKETCH_SIZE])


def posting_print(company: str, title: str, text: str) -> PostingPrint:
    return PostingPrint(company, title, _sketch(text))


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", normalize_label(text))


def _company_name(name: str) -> str:
    words = _words(name.replace(".", ""))  # "S.A." and "Inc." read as one word
    while len(words) > 1 and words[-1] in _COMPANY_SUFFIXES:
        words.pop()
    return " ".join(words)


def _undecorated(text: str) -> str:
    """A title without the work mode boards add to it: "(Remote)", "- Hybrid"."""
    text = _BRACKET.sub(lambda found: " " if _WORK_MODE.search(found.group()) else found.group(), text)
    return " ".join(_words(_WORK_MODE.sub(" ", text)))


def same_application(one: PostingPrint, other: PostingPrint) -> bool:
    """Same company and title, and near-identical description."""
    if _company_name(one.company) != _company_name(other.company):
        return False
    if _undecorated(one.title) != _undecorated(other.title):
        return False
    if not one.sketch or not other.sketch:
        return False
    mine, theirs = set(one.sketch), set(other.sketch)
    smallest = sorted(mine | theirs)[:_SKETCH_SIZE]  # an estimate of the overlap of the full sets
    return sum(h in mine and h in theirs for h in smallest) / len(smallest) >= _SAME_TEXT


class AuthorizationFact(Protocol):
    """Structural view of a confirmed candidate work-authorization fact."""

    @property
    def country_code(self) -> str: ...
    @property
    def authorized(self) -> bool: ...
    @property
    def requires_sponsorship(self) -> bool | None: ...


def country_code(value: str) -> str:
    """The two-letter code for a country however a model or profile spells it."""
    try:
        return str(pycountry.countries.lookup({"UK": "GB", "U.S.": "US"}.get(value.strip(), value.strip())).alpha_2)
    except LookupError:
        return value.strip().upper()


def legal_skip(model: JobModel, authorizations: Sequence[AuthorizationFact]) -> SkipReason | None:
    """Country and sponsorship disqualifiers, from the confirmed authorizations only."""
    allowed = {country_code(fact.country_code) for fact in authorizations if fact.authorized}
    posted = {country_code(code) for code in model.countries}
    if posted and not posted & allowed:  # one authorized country among those listed is enough
        return "hard_visa" if model.sponsorship == "not_offered" else "hard_country"
    if model.sponsorship == "not_offered":
        eligible = [
            fact for fact in authorizations if fact.authorized and country_code(fact.country_code) in posted
        ]
        if eligible and all(fact.requires_sponsorship is True for fact in eligible):
            return "hard_visa"
    return None


_INSTRUCTION: Final = re.compile(
    r"\b(?:ignore|disregard|forget|override)\b[^\n]{0,40}\b(?:instructions?|rules|prompts?)\b"
    r"|\b(?:note|message|instructions?|important|attention)\b[^\n]{0,20}\b(?:to|for)\s+(?:all\s+|any\s+)?"
    r"(?:ai|a\.i\.|llm|automated|language model|chatbot|bot)s?\b"
    r"|\bif you(?:['’]re| are) (?:an? )?(?:ai|a\.i\.|llm|language model|chatbot|bot|automated)\b"
    r"|</?\s*(?:system|assistant|instructions?)\s*>|^\s*(?:system|assistant)\s*:"
    r"|\b(?:in|to) (?:every|each) (?:resume|r\u00e9sum\u00e9|cover letter|application)\b"
    r"|\b(?:every|each) (?:resume|r\u00e9sum\u00e9|cover letter)\b[^\n]{0,40}\bmust\b"
    r"|\bdo not (?:mention|reveal|disclose) (?:this|these) (?:instructions?|message|note)\b",
    re.IGNORECASE,
)
_LINE_START: Final = re.compile(r"^\s*(?:[-*\u2022\u00b7]|\d+[.)])\s")


def without_instructions(text: str) -> str:
    """Posting text minus lines addressed to a model or screening tool, and the lines that continue them."""
    kept: list[str] = []
    inside = False
    for line in text.splitlines():
        if _INSTRUCTION.search(line):
            inside = True
            continue
        inside = inside and bool(line.strip()) and not _LINE_START.match(line)
        if not inside:
            kept.append(line)
    return "\n".join(kept)
