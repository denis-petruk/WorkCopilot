"""Which posting titles to download. Pure: nothing leaves this computer."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

LEVELS: Final = {"intern": 0, "junior": 1, "mid": 2, "senior": 3, "staff": 4}
_ANY_LEVEL: Final = 6
# Level words of a title; one that names two levels counts as the lower one.
_LEVEL_WORDS: Final[tuple[tuple[int, re.Pattern[str]], ...]] = (
    (0, re.compile(r"\b(?:intern|internship|co op)\b")),
    (1, re.compile(r"\b(?:junior|jr|entry level|new grad|graduate)\b")),
    (2, re.compile(r"\b(?:intermediate|mid|mid level)\b")),
    (3, re.compile(r"\b(?:senior|sr)\b")),
    (4, re.compile(r"\b(?:staff|lead)\b")),
    (5, re.compile(r"\b(?:principal|distinguished|fellow)\b")),
    (6, re.compile(r"\b(?:director|head of|vp|vice president|chief)\b")),
)
_TOO_BROAD: Final = frozenset(
    "engineer developer analyst manager consultant specialist associate assistant coordinator founder owner".split()
)


def _words(title: str) -> str:
    """Case-folded words only, so ``Full-Stack`` and ``AI/ML`` compare as plain words (``c#``, ``c++`` stay)."""
    return " ".join(re.findall(r"[\w#+]+", unicodedata.normalize("NFKC", title).casefold()))


def _phrase(title: str) -> str:
    """A title without its level words and team suffix; empty when what is left matches nearly everything."""
    words = _words(re.split(r"[,(|@]| [-–—] ", title)[0])
    for _, pattern in _LEVEL_WORDS:
        words = pattern.sub(" ", words)
    words = " ".join(word for word in words.split() if word not in ("i", "ii", "iii", "iv"))
    return "" if words in _TOO_BROAD else words


@dataclass(frozen=True, slots=True)
class SearchPlan:
    titles: tuple[str, ...]
    max_rank: int = _ANY_LEVEL

    def accepts(self, title: str) -> bool:
        words = _words(title)
        plain = words.replace("technical staff", "technical")  # "Member of Technical Staff" is no level
        rank = next((rank for rank, pattern in _LEVEL_WORDS if pattern.search(plain)), 0)
        return rank <= self.max_rank and any(f" {phrase} " in f" {words} " for phrase in self.titles)


def plan_from_titles(titles: Sequence[str], level: str | None = None) -> SearchPlan:
    phrases = tuple(dict.fromkeys(filter(None, map(_phrase, titles))))
    return SearchPlan(phrases, _ANY_LEVEL if level is None else LEVELS[level])


@dataclass(frozen=True, slots=True)
class SearchQuery:
    """What one search looks for."""

    plan: SearchPlan
    country_code: str
    region: str | None = None
    city: str | None = None
