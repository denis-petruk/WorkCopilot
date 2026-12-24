"""Which posting is which, what a posting may not tell a model, and where the owner may work. Pure."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from typing import Final, Protocol

import pycountry

from job_automation.jobs.domain.models import JobModel, SkipReason

_NOT_THE_NAME = frozenset("inc llc ltd corp corporation co gmbh remote hybrid onsite".split())


def normalize_label(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _words(text: str) -> list[str]:
    return [word for word in re.findall(r"\w+", normalize_label(text)) if word not in _NOT_THE_NAME]


def same_application(one: tuple[str, str], other: tuple[str, str]) -> bool:
    """Whether two (company, title) pairs name one job: a repost gets a new board id but keeps both."""
    return [*map(_words, one)] == [*map(_words, other)]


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
