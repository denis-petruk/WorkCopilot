"""Classify a board's free-text location into country, region and work mode, per listed segment. Pure."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Final, Literal

import pycountry

from job_automation.jobs.domain.policies import (
    CA_REGIONS,
    US_REGIONS,
    normalize_label,
    region_code,
    region_matches,
)

Mode = Literal["onsite", "hybrid", "remote"]
_CA_PROVINCES: Final = (
    *(name.casefold().removesuffix(" and labrador") for _, name in CA_REGIONS), "québec",
)  # fmt: skip
_CA_CODES: Final = frozenset(code for code, _ in CA_REGIONS) - {"NL"}  # "NL" is mostly the Netherlands
_CA_CITIES: Final = (
    "toronto", "vancouver", "montreal", "montréal", "ottawa", "calgary", "edmonton", "waterloo", "kitchener",
    "mississauga", "winnipeg", "quebec city", "halifax", "markham", "brampton", "burnaby", "gta",
    "greater toronto area",
)  # fmt: skip
_US_STATES: Final = tuple(name.casefold() for _, name in US_REGIONS)
# "CA" is left out: California or Canada, decided by its neighbours
_US_CODES: Final = frozenset(code for code, _ in US_REGIONS) - {"CA"}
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
class _Part:
    """What one comma-separated part of a place names."""

    text: str
    countries: frozenset[str] = frozenset()
    wide: frozenset[str] = frozenset()
    elsewhere: bool = False
    ca_code: bool = False
    province: bool = False
    state: bool = False
    ca_city: bool = False
    other_city: bool = False


@dataclass(frozen=True, slots=True)
class Segment:
    """One place a posting names. ``countries`` empty with ``wide`` set means open beyond one country."""

    countries: frozenset[str]
    wide: frozenset[str]  # "global", "north_america", "americas"
    ca_ambiguous: bool  # a lone "CA"
    parts: tuple[_Part, ...]  # in order, for a city search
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


def _short_code(original: str) -> Literal["CA", "province", "state"] | None:
    """A two-letter code standing for a whole part; "CA" is left for its neighbours to decide."""
    code = original.upper().strip(".")
    if code == "CA" and len(original) <= 3:
        return "CA"
    if original.isupper() and code in _CA_CODES:
        return "province"
    if original.isupper() and code in _US_CODES:
        return "state"
    return None


def _regions(cleaned: str) -> tuple[str, set[str], bool]:
    """Strip region words from a part: the rest, the wide regions it names, and whether it names another one."""
    wide: set[str] = set()
    for pattern, label in ((_GLOBAL, "global"), (_NORTH_AMERICA, "north_america"), (_AMERICAS_WORD, "americas")):
        if _ELSEWHERE.search(cleaned):
            break
        if pattern.search(cleaned):
            wide.add(label)
            cleaned = pattern.sub(" ", cleaned)
    elsewhere = _ELSEWHERE.search(cleaned) is not None
    return _ELSEWHERE.sub(" ", cleaned), wide, elsewhere


def _places(cleaned: str) -> tuple[str, set[str], bool, bool, bool]:
    """Strip the places a part names: the rest, the countries, and whether it names a state, province or city."""
    cleaned, state = _named(cleaned, _US_STATES)
    cleaned, province = _named(cleaned, _CA_PROVINCES)
    cleaned, ca_city = _named(cleaned, _CA_CITIES)
    countries: set[str] = set()
    for name, alpha in _COUNTRIES:
        if name in cleaned:
            cleaned, hit = _named(cleaned, (re.escape(name),))
            if hit:
                countries.add(alpha)
    return cleaned, countries, state, province, ca_city


def _is_us_namesake(token: str, following: str) -> bool:
    """"Vancouver, WA" and "Waterloo, Iowa" are in the United States."""
    return following in _US_CODES or (
        following.casefold() in _US_STATES and token.casefold() in ("vancouver", "waterloo")
    )


def _part(token: str, following: str) -> _Part | None:
    """None when the part is nothing but mode words."""
    cleaned = _MODE_WORDS.sub(" ", token.casefold())
    cleaned = " ".join(cleaned.split()).strip(" .-–—")
    if not cleaned:
        return None
    original = token.strip()
    if code := _short_code(original):
        return _Part(cleaned, ca_code=code == "CA", province=code == "province", state=code == "state")
    coded = {{"UK": "GB", "CAN": "CA"}.get(match, "US") for match in _CODE_WORDS.findall(original)}
    rest, wide, elsewhere = _regions(cleaned)
    rest, named, state, province, ca_city = _places(rest)
    ca_city = ca_city and not _is_us_namesake(token, following)
    return _Part(
        cleaned,
        countries=frozenset(coded | named),
        wide=frozenset(wide),
        elsewhere=elsewhere,
        province=province,
        state=state,
        ca_city=ca_city,
        other_city=bool(rest.strip() and not (state or province or ca_city)),
    )


def _home_countries(parts: list[_Part]) -> tuple[set[str], bool]:
    """The countries the parts add up to, and whether a lone "CA" is still undecided."""
    countries = {country for part in parts for country in part.countries}
    canadian = any(part.province or part.ca_city for part in parts)
    us_part = any(part.state for part in parts)
    if canadian:
        countries.add("CA")
    if us_part:
        countries.add("US")
    if not any(part.ca_code for part in parts) or canadian or "CA" in countries:
        return countries, False
    if us_part or any(part.other_city for part in parts):
        countries.add("US")  # "San Francisco, CA"
        return countries, False
    return countries, True


def _segment(raw: str) -> Segment:
    tokens = tuple(
        part.strip(" .-–—") for part in re.split(r",|:|\(|\)|\[|\]|\s[-–—]\s", raw) if part.strip(" .-–—")
    )
    followings = [*(token.strip(" .") for token in tokens[1:]), ""]
    parts = [found for token, following in zip(tokens, followings, strict=False) if (found := _part(token, following))]
    countries, ambiguous = _home_countries(parts)
    wide = {label for part in parts for label in part.wide}
    if countries:
        wide.clear()  # "Anywhere in the United States" is scoped to that country
    elif any(part.elsewhere for part in parts) and not wide:
        countries.add("ZZ")  # a named region that no home country here belongs to
    return Segment(
        frozenset(countries), frozenset(wide), ambiguous, tuple(parts), any(part.state for part in parts),
    )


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
        if not segment.parts and not segment.wide:  # nothing but mode words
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


def _names_city(segment: Segment, city: str, home: str, region: str) -> bool:
    """Whether a part is this city and nothing puts it elsewhere. The next part decides when it is a region;
    otherwise the city must be a known one of ``home`` or the segment must name ``home``."""
    for part, after in zip(segment.parts, (*segment.parts[1:], _Part("")), strict=False):
        if normalize_label(part.text) != normalize_label(city):
            continue
        if region_code(home, after.text):
            if region_matches(home, region, after.text):
                return True
        elif after.countries - {home} or (after.state and home != "US") or (after.province and home != "CA"):
            continue  # "London, UK", "Vancouver, WA"
        elif (home == "CA" and part.ca_city) or any(home in other.countries for other in segment.parts):
            return True
    return False


def match_location(raw: str, country: str, city: str | None = None, region: str | None = None) -> Match | None:
    """Whether a search for ``country`` (or for one city in it) should keep a posting located at ``raw``.

    A country search keeps onsite and hybrid places in that country and remote open to it, including a
    region that contains it. A city search keeps only a posting that names that city, in any work mode.
    """
    home = country.upper()
    found = parse_location(raw)
    if city:
        if not region or not any(_names_city(segment, city, home, region) for segment in found.segments):
            return None
        return Match(found.mode, home, city, region_code(home, region) or region.upper())
    for segment in found.segments:
        if home in segment.countries:
            return Match(found.mode, home)
    if any(_covers(segment, found.mode, home) for segment in found.segments):
        return Match("remote", None)
    return None


def within_reach(raw: str, country: str, city: str | None, region: str | None) -> bool:
    """Whether someone in this home region can take the job without moving: remote, there, or no place named."""
    home, found = country.upper(), parse_location(raw)
    if found.mode == "remote" or not (city or region):
        return True
    for segment in (s for s in found.segments if home in s.countries):
        named = [p for p in segment.parts if p.province or p.state or p.ca_city or p.other_city]
        if not named or any(
            region_matches(home, region, part.text) or (city and _named(part.text, (re.escape(city.casefold()),))[1])
            for part in named
        ):
            return True
    return False
