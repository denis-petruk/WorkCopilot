"""Classify a board's free-text location into country, region and work mode, per listed segment. Pure."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Final, Literal

import pycountry

from job_automation.jobs.domain.policies import normalize_label, region_code, region_matches

Mode = Literal["onsite", "hybrid", "remote"]
_CA_PROVINCES: Final = (
    "alberta", "british columbia", "manitoba", "new brunswick", "newfoundland", "nova scotia",
    "northwest territories", "nunavut", "ontario", "prince edward island", "quebec", "québec",
    "saskatchewan", "yukon",
)  # fmt: skip
_CA_CODES: Final = frozenset("AB BC MB NB NS NT NU ON PE QC SK YT".split())  # "NL" is mostly the Netherlands
_CA_CITIES: Final = (
    "toronto", "vancouver", "montreal", "montréal", "ottawa", "calgary", "edmonton", "waterloo", "kitchener",
    "mississauga", "winnipeg", "quebec city", "halifax", "markham", "brampton", "burnaby", "gta",
    "greater toronto area",
)  # fmt: skip
_US_STATES: Final = (
    "alabama", "alaska", "arizona", "arkansas", "california", "colorado", "connecticut", "delaware",
    "district of columbia", "florida", "georgia", "hawaii", "idaho", "illinois", "indiana", "iowa", "kansas",
    "kentucky", "louisiana", "maine", "maryland", "massachusetts", "michigan", "minnesota", "mississippi",
    "missouri", "montana", "nebraska", "nevada", "new hampshire", "new jersey", "new mexico", "new york",
    "north carolina", "north dakota", "ohio", "oklahoma", "oregon", "pennsylvania", "rhode island",
    "south carolina", "south dakota", "tennessee", "texas", "utah", "vermont", "virginia", "washington",
    "west virginia", "wisconsin", "wyoming",
)  # fmt: skip
_US_CODES: Final = frozenset(
    "AL AK AZ AR CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK "
    "OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split()
)  # "CA" is left out: California or Canada, decided by its neighbours
_AMERICAS: Final = frozenset("CA US MX BR AR CO CL PE CR UY".split())
_GLOBAL = re.compile(r"\b(?:anywhere|global|globally|worldwide|distributed)\b")
_NORTH_AMERICA = re.compile(r"\b(?:north america|northern america|namer|nam)\b")
_AMERICAS_WORD = re.compile(r"\b(?:americas|amer)\b")
_ELSEWHERE = re.compile(r"\b(?:latin america|latam|south america|central america|emea|apac|europe|asia|africa)\b")
_MODE_WORDS = re.compile(r"\b(?:fully[- ]remote|remote(?:[- ]first|[- ]friendly)?|hybrid|on[- ]?site|in[- ]office)\b")
_ALIASES: Final = {
    "canada": "CA", "united states of america": "US", "united states": "US", "usa": "US", "united kingdom": "GB",
    "england": "GB", "scotland": "GB", "south korea": "KR", "vietnam": "VN", "russia": "RU", "czech republic": "CZ",
}  # fmt: skip
_COUNTRIES: Final = tuple(
    sorted(
        {
            **{
                name.casefold(): item.alpha_2
                for item in pycountry.countries
                for name in (item.name, getattr(item, "common_name", item.name))
            },
            **_ALIASES,
        }.items(),
        key=lambda pair: -len(pair[0]),
    )
)
_CODE_WORDS = re.compile(r"(?<![\w.])(?:U\.S\.A?\.?|USA?|UK|CAN)(?![\w])")


@dataclass(frozen=True, slots=True)
class Segment:
    """One place a posting names. ``countries`` empty with ``wide`` set means open beyond one country."""

    countries: frozenset[str]
    wide: frozenset[str]  # "global", "north_america", "americas"
    ca_ambiguous: bool  # a lone "CA"
    tokens: tuple[str, ...]  # the named parts, in order, for a city search
    in_state: bool = False  # names a US state


@dataclass(frozen=True, slots=True)
class Location:
    mode: Mode
    segments: tuple[Segment, ...]


@dataclass(frozen=True, slots=True)
class Match:
    mode: Mode
    country: str | None  # None = the job description decides (region-wide or unknown)
    city: str | None = None
    region: str | None = None


def _named(text: str, names: tuple[str, ...]) -> tuple[str, bool]:
    found = False
    for name in names:
        text, hits = re.subn(rf"(?<!\w){name}(?!\w)", " ", text)
        found = found or bool(hits)
    return text, found


def _segment(raw: str) -> Segment:
    countries: set[str] = set()
    wide: set[str] = set()
    elsewhere = False
    tokens = tuple(
        part.strip(" .-–—") for part in re.split(r",|:|\(|\)|\[|\]|\s[-–—]\s", raw) if part.strip(" .-–—")
    )
    kept: list[str] = []
    ca_city = province = us_part = other_city = ca_code = False
    for index, token in enumerate(tokens):
        cleaned = _MODE_WORDS.sub(" ", token.casefold())
        cleaned = " ".join(cleaned.split()).strip(" .-–—")
        if not cleaned:
            continue
        original = token.strip()
        kept.append(cleaned)
        code = original.upper().strip(".")
        if code == "CA" and len(original) <= 3:
            ca_code = True
            continue
        if code in _CA_CODES and original.isupper():
            province = True
            continue
        if code in _US_CODES and original.isupper():
            us_part = True
            continue
        for match in _CODE_WORDS.findall(original):
            countries.add({"UK": "GB", "CAN": "CA"}.get(match, "US"))
        for pattern, label in ((_GLOBAL, "global"), (_NORTH_AMERICA, "north_america"), (_AMERICAS_WORD, "americas")):
            if _ELSEWHERE.search(cleaned):
                break
            if pattern.search(cleaned):
                wide.add(label)
                cleaned = pattern.sub(" ", cleaned)
        if _ELSEWHERE.search(cleaned):
            elsewhere = True
            cleaned = _ELSEWHERE.sub(" ", cleaned)
        cleaned, state = _named(cleaned, _US_STATES)
        cleaned, in_province = _named(cleaned, _CA_PROVINCES)
        cleaned, in_city = _named(cleaned, _CA_CITIES)
        for name, alpha in _COUNTRIES:
            if name in cleaned:
                cleaned, hit = _named(cleaned, (re.escape(name),))
                if hit:
                    countries.add(alpha)
        following = tokens[index + 1].strip(" .") if index + 1 < len(tokens) else ""
        # "Vancouver, WA" and "Waterloo, Iowa" are in the United States
        if following in _US_CODES or (
            following.casefold() in _US_STATES and token.casefold() in ("vancouver", "waterloo")
        ):
            in_city = False
        province = province or in_province
        ca_city = ca_city or in_city
        us_part = us_part or state
        if cleaned.strip() and not (state or in_province or in_city):
            other_city = True
    ambiguous = False
    if province or ca_city:
        countries.add("CA")
    if us_part:
        countries.add("US")
    if ca_code and not (province or ca_city or "CA" in countries):
        if other_city or us_part:
            countries.add("US")  # "San Francisco, CA"
        else:
            ambiguous = True
    if countries:
        wide.clear()  # "Anywhere in the United States" is scoped to that country
    if elsewhere and not countries and not wide:
        countries.add("ZZ")  # a named region that no home country here belongs to
    return Segment(frozenset(countries), frozenset(wide), ambiguous, tuple(kept), us_part)


def parse_location(raw: str) -> Location:
    text = raw.replace("Newfoundland and Labrador", "Newfoundland")
    lowered = text.casefold()
    mode: Mode = "onsite"
    if re.search(r"\bhybrid\b", lowered):
        mode = "hybrid"
    elif re.search(r"\bremote\b", lowered) or _GLOBAL.search(lowered):
        mode = "remote"
    segments: list[Segment] = []
    for part in re.split(r"[;|/•\n]|\s(?:or|and|&)\s", text, flags=re.I):
        if not part.strip():
            continue
        segment = _segment(part)
        if not segment.tokens and not segment.wide:  # nothing but mode words
            if not re.search(r"\bremote\b", part, re.I):
                continue
            segment = Segment(frozenset(), frozenset({"global"}), False, ())
        segments.append(segment)
    if any("US" in s.countries and s.in_state for s in segments):  # "Remote - CA; Remote - TX" is California
        segments = [
            replace(s, ca_ambiguous=False, countries=frozenset({"US"})) if s.ca_ambiguous else s for s in segments
        ]
    if mode == "onsite" and any(s.wide for s in segments):
        mode = "remote"
    return Location(mode, tuple(segments))


def _covers(segment: Segment, mode: Mode, home: str) -> bool:
    if "global" in segment.wide:
        return True
    if "north_america" in segment.wide and home in ("CA", "US", "MX"):
        return True
    if "americas" in segment.wide and home in _AMERICAS:
        return True
    return segment.ca_ambiguous and mode == "remote" and home == "CA"


def match_location(raw: str, country: str, city: str | None = None, region: str | None = None) -> Match | None:
    """Whether a search for ``country`` (or for one city in it) should keep a posting located at ``raw``.

    A country search keeps onsite and hybrid places in that country and remote open to it, including a
    region that contains it. A city search keeps only that city, onsite or hybrid.
    """
    home = country.upper()
    found = parse_location(raw)
    if city:
        if found.mode == "remote" or not region:
            return None
        for segment in found.segments:
            if segment.countries - {home}:
                continue
            for first, second in zip(segment.tokens, segment.tokens[1:], strict=False):
                if normalize_label(first) == normalize_label(city) and region_code(home, second):
                    if region_matches(home, region, second):
                        return Match(found.mode, home, city, second.upper())
        return None
    for segment in found.segments:
        if home in segment.countries:
            return Match(found.mode, home)
    if any(_covers(segment, found.mode, home) for segment in found.segments):
        return Match("remote", None)
    return None
