"""Whether a board's free-text place is open to someone in one country, and near their home. Pure."""

from __future__ import annotations

import re
from itertools import pairwise
from typing import Final

import pycountry

from job_automation.jobs.domain.policies import CA_REGIONS, US_REGIONS, region_code, region_matches

_CITIES: Final = (
    "toronto", "vancouver", "montreal", "montréal", "ottawa", "calgary", "edmonton", "waterloo", "kitchener",
    "mississauga", "winnipeg", "quebec city", "halifax", "markham", "brampton", "burnaby", "gta",
)  # fmt: skip
_CODES: Final = {  # "CA" is California or Canada, decided by its neighbours; "NL" is mostly the Netherlands
    **{code: "US" for code, _ in US_REGIONS if code != "CA"},
    **{code: "CA" for code, _ in CA_REGIONS if code != "NL"},
    "US": "US", "USA": "US", "U.S.": "US", "UK": "GB", "CAN": "CA",
}  # fmt: skip
_NAMES: Final = {
    **{name.casefold(): item.alpha_2 for item in pycountry.countries
       for name in (item.name, getattr(item, "common_name", item.name))},
    **{name.casefold(): "US" for _, name in US_REGIONS}, **{name.casefold(): "CA" for _, name in CA_REGIONS},
    **dict.fromkeys(_CITIES, "CA"), "united states of america": "US", "england": "GB", "scotland": "GB",
    "south korea": "KR", "vietnam": "VN", "russia": "RU", "québec": "CA", "newfoundland": "CA",
}  # fmt: skip
_NAMED: Final = re.compile(rf"(?<!\w)(?:{'|'.join(map(re.escape, sorted(_NAMES, key=len, reverse=True)))})(?!\w)")
_CODED: Final = re.compile(r"(?<![\w.])(?:U\.S\.|USA?|UK|CAN)(?!\w)")
_WIDE: Final = (
    (re.compile(r"\b(?:anywhere|global|globally|worldwide|distributed)\b"), None),
    (re.compile(r"\b(?:north america|northern america|namer|nam)\b"), frozenset({"CA", "US", "MX"})),
    (re.compile(r"\b(?:americas|amer)\b"), frozenset("CA US MX BR AR CO CL PE CR UY".split())),
)
_ELSEWHERE: Final = re.compile(
    r"\b(?:latin america|latam|south america|central america|emea|apac|europe|asia|africa)\b"
)
_MODE: Final = re.compile(r"\b(?:fully[- ])?remote(?:[- ]first|[- ]friendly)?\b|\bhybrid\b|\bon[- ]?site\b", re.I)


def _segments(raw: str) -> list[list[str]]:
    """The places a text lists, each as its comma-separated parts without words for the way of working."""
    places = re.split(r"[;|/•\n]|\s(?:or|and|&)\s", raw, flags=re.I)
    split = ([part.strip(" .-–—") for part in re.split(r"[,:()\[\]]|\s[-–—]\s", place)] for place in places)
    bare = ([_MODE.sub(" ", part).strip(" .-–—") for part in parts] for parts in split)
    return [[part for part in parts if part] for parts in bare]


def _countries(parts: list[str]) -> set[str]:
    """The countries one place names; "CA" stands for itself until a neighbour decides."""
    found: set[str] = set()
    for part, after in pairwise([*parts, ""]):
        if part == "CA":
            continue
        named = {name: _NAMES[name] for name in _NAMED.findall(part.casefold())}
        if _CODES.get(after) == "US" or _NAMES.get(after.casefold()) == "US":  # "Vancouver, WA"
            named = {name: code for name, code in named.items() if name not in _CITIES}
        found |= {*named.values(), *(_CODES[code] for code in _CODED.findall(part))}
        found |= {_CODES[part]} if part in _CODES else set()
    if "CA" in parts and "CA" not in found:
        found.add("CA?" if parts == ["CA"] else "US")  # "San Francisco, CA"
    return found


def open_to(raw: str, country: str, city: str | None = None, region: str | None = None) -> bool:
    """Remote for ``country``, or an office there: with a home city or region given, only one within reach of it."""
    text = raw.casefold()
    remote, segments = re.search(r"\bremote\b", text) is not None, _segments(raw)
    named = [_countries(parts) for parts in segments]
    if any("US" in found for found in named):  # "Remote - CA; Remote - TX" is California
        named = [{"US" if code == "CA?" else code for code in found} for found in named]
    elif remote:
        named = [{"CA" if code == "CA?" else code for code in found} for found in named]
    here = [parts for parts, found in zip(segments, named, strict=True) if country in found]
    if not here:
        if any(named) or _ELSEWHERE.search(text):
            return False
        wide = [members for pattern, members in _WIDE if pattern.search(text)]
        return any(members is None or country in members for members in wide) if wide else remote
    if remote or not (city or region):
        return True
    return any(_near(parts, country, city or "", region or "") for parts in here)


def _near(parts: list[str], country: str, city: str, region: str) -> bool:
    """An office in the home city or region, or one that names nothing but the country."""
    for part, after in pairwise([*parts, ""]):
        elsewhere = region and region_code(country, after) and not region_matches(country, region, after)
        if region_matches(country, region, part) or (city.casefold() == part.casefold() and not elsewhere):
            return True
    return all(part.casefold() not in _CITIES and region_code(country, part) is None for part in parts) and (
        len(parts) == 1 or not city)
