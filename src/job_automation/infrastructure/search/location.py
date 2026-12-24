"""A first look at the place a board names. Coarse on purpose: the model reads the posting itself afterwards."""

from __future__ import annotations

import re
from typing import Final

import pycountry

_CITIES: Final = {
    "toronto": "ON", "ottawa": "ON", "waterloo": "ON", "kitchener": "ON", "mississauga": "ON", "markham": "ON",
    "brampton": "ON", "gta": "ON", "vancouver": "BC", "burnaby": "BC", "montreal": "QC", "montréal": "QC",
    "quebec city": "QC", "québec": "QC", "calgary": "AB", "edmonton": "AB", "winnipeg": "MB", "halifax": "NS",
}  # fmt: skip
_US_CITIES: Final = {
    "new york city": "NY", "nyc": "NY", "san francisco": "CA", "bay area": "CA", "los angeles": "CA", "san diego": "CA",
    "san jose": "CA", "palo alto": "CA", "mountain view": "CA", "seattle": "WA", "austin": "TX", "dallas": "TX",
    "houston": "TX", "boston": "MA", "chicago": "IL", "denver": "CO", "atlanta": "GA", "miami": "FL",
    "philadelphia": "PA", "portland": "OR", "salt lake city": "UT", "minneapolis": "MN", "detroit": "MI",
}  # fmt: skip
_Place = tuple[str, str | None]  # country, region
_REGIONS: Final[dict[str, _Place]] = {
    label: (item.country_code, item.code[3:])
    for item in pycountry.subdivisions if item.country_code in ("CA", "US") for label in (item.code[3:], item.name)
}  # fmt: skip
_NAMES: Final[dict[str, _Place]] = {
    **{name.casefold(): (item.alpha_2, None) for item in pycountry.countries
       for name in (item.name, getattr(item, "common_name", item.name))},
    **{name.casefold(): place for name, place in _REGIONS.items() if len(name) > 2},
    **{city: ("CA", region) for city, region in _CITIES.items()},
    **{city: ("US", region) for city, region in _US_CITIES.items()},
    "england": ("GB", None), "scotland": ("GB", None), "south korea": ("KR", None), "vietnam": ("VN", None),
}  # fmt: skip
_CODES: Final[dict[str, _Place]] = {  # "NL" is mostly the Netherlands
    **{code: place for code, place in _REGIONS.items() if len(code) == 2 and code not in ("CA", "NL")},
    **dict.fromkeys(("US", "USA", "U.S."), ("US", None)), "UK": ("GB", None), "CAN": ("CA", None),
}  # fmt: skip
_NAMED: Final = re.compile(rf"(?<!\w)(?:{'|'.join(map(re.escape, sorted(_NAMES, key=len, reverse=True)))})(?!\w)")
_CODED: Final = re.compile(r"(?<![\w.])(?:U\.S\.|USA|CAN|[A-Z]{2})(?!\w)")
_WIDE: Final = re.compile(r"\b(?:remote|anywhere|global(?:ly)?|worldwide|distributed|north america|americas)\b")
_ELSEWHERE: Final = re.compile(r"\b(?:latin america|latam|south america|emea|apac|europe|asia|africa)\b")
_REMOTE: Final = re.compile(r"\b(?:fully[- ])?remote\b", re.IGNORECASE)


def _places(raw: str) -> set[_Place]:
    """Every country and region the text names. "CA" is California after a city or beside the US, else Canada."""
    found = {_NAMES[name] for name in _NAMED.findall(raw.casefold())}
    codes = _CODED.findall(raw)
    found |= {_CODES[code] for code in codes if code in _CODES}
    if "CA" in codes:
        american = any(country == "US" for country, _ in found) or re.search(r"\w,\s*CA\b", _REMOTE.sub("", raw))
        found.add(("US", "CA") if american else ("CA", None))
    return found


def open_to(raw: str, country: str, city: str | None = None, region: str | None = None) -> bool:
    """Remote or an office in ``country``; with a home given, not an office that is only in other regions."""
    found, wide = _places(raw), _WIDE.search(raw.casefold()) is not None
    if city and re.search(rf"(?<!\w){re.escape(city)}(?!\w)", raw, re.IGNORECASE) and (
        not found or country in {named for named, _ in found}
    ):
        return True  # their own city, in any country
    regions = {where for named, where in found if named == country}
    if not regions:
        return wide and not found and not _ELSEWHERE.search(raw.casefold())
    home = {where for _, where in _places(f"{city or ''}, {region or ''}")} - {None}
    return wide or not home or regions == {None} or bool(regions & home)
