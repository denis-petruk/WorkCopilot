"""Countries by the names people and forms give them. Codes are ISO 3166 alpha-2."""

from __future__ import annotations

import re
from typing import Final

import pycountry

_A_STATE_TOO: Final = ("GE", "JE")  # a form that says Georgia or Jersey mostly means the US
_ALIASES: Final = {  # matched as written: bare codes like NO, IN, CA are words
    "US": ("US", "U.S.", "USA", "U.S.A.", "United States of America"), "GB": ("UK", "U.K.", "Great Britain"),
    "KP": ("DPRK",), "RU": ("Russia",), "TR": ("Turkey",), "CZ": ("Czech Republic",),
}  # fmt: skip
NAMES: Final = {c.alpha_2: getattr(c, "common_name", c.name) for c in pycountry.countries}


def country_name(code: str) -> str:
    """The everyday name, or what was given when that is no code."""
    return str(NAMES.get(code, code))


def country_code(value: str) -> str:
    """The code for a country however a model, a form or a person spells it; unknown text comes back in capitals."""
    known = next((code for code, names in _ALIASES.items() if value.strip() in names), value.strip())
    try:
        return str(pycountry.countries.lookup(known).alpha_2)
    except LookupError:
        return value.strip().upper()


def country_codes(text: str) -> list[str]:
    """Every country the text names, by name or an unambiguous alias; "New Mexico" and "Georgia" are none."""
    return [
        c.alpha_2
        for c in pycountry.countries if c.alpha_2 not in _A_STATE_TOO
        if re.search(rf"\b(?<!New )(?:{re.escape(c.name)}|{re.escape(NAMES[c.alpha_2])})\b", text, re.IGNORECASE)
        or any(re.search(rf"(?<!\w){re.escape(alias)}(?!\w)", text) for alias in _ALIASES.get(c.alpha_2, ()))
    ]


def region_name(country: str, region: str) -> str:
    """"Missouri" for US and MO; the region as given when that is no code."""
    return next((s.name for s in pycountry.subdivisions if s.code == f"{country}-{region}"), region)
