"""Pay questions: the top of the range the posting gives for the applicant's country, else the model's estimate."""

from __future__ import annotations

import re
from typing import Final

from job_automation.jobs.domain.policies import normalize_label

_CURRENCY: Final = {"CA": "CAD", "US": "USD"}  # the two whose "$" has to be told apart
_CODE = r"(?:CAD|USD|EUR|GBP|AUD|CA|US|C|A)"
_AMOUNT = rf"(?:\$?{_CODE}\s?)?[$€£]?\s?(\d{{1,3}}(?:,\d{{3}})+|\d{{2,6}})(?:\.\d\d)?\s?([kK]\b)?"
_RANGE = re.compile(rf"{_AMOUNT}\s*(?:{_CODE}\s*)?(?:-|–|—|\bto\b|\band\b)\s*{_AMOUNT}")  # noqa: RUF001
_WORDS = {
    "CAD": re.compile(r"\bCAD\b|\bCA?\$|\bCanad\w*|\bCAN\b"),
    "USD": re.compile(r"\bUSD\b|\bUS\$|\bU\.S\.|\bUS\b|\bUnited States\b"),
}
_OTHER_MONEY = re.compile(r"€|£|\b(?:EUR|GBP|AUD)\b")
_NOT_BASE = re.compile(r"\bOTE\b|on[- ]target|bonus|commission|equity|\bhour|per month|monthly", re.IGNORECASE)
# "The range for this position, including bonuses, is ...": the only range such a posting gives.
_BONUS_INSIDE = re.compile(
    r"\bincluding (?:any )?(?:commissions?|bonus(?:es)?)(?: ?(?:and/or|and|or|,) ?(?:commissions?|bonus(?:es)?))*",
    re.IGNORECASE,
)
_LEAST, _MOST = 20_000, 1_000_000  # a yearly wage, not a headcount or the size of a fund

_PAY = re.compile(r"\b(?:salar(?:y|ies)|compensation|pay|wages?|remuneration|ctc)\b")
_WANTED = re.compile(r"\b(?:expect\w*|desired?|target|requirements?|looking for|seeking|range|band)\b")
_NOT_EXPECTED = re.compile(  # what I earn or earned, the least I would take, and other kinds of pay
    r"\b(?:(?:current|present|previous|last|past)(?! (?:\w+ )?(?:expect|requirement|desired))|history|minimum|lowest|"
    r"least|hourly|per hour|daily|day rate|equity|bonus|commission|overtime|certify|confirm|acknowledge|understand|"
    r"above|exceeds?|outside|higher|more than|not)\b"
)
_IN_THE_RANGE = re.compile(
    r"\b(?:within|align\w*|in line with|comfortable|meets?|fits?|match(?:es)?|works? for you|accept\w*|ok(?:ay)?)\b"
    r".*\b(?:range|band|salary|pay|compensation)\b"
)


def is_pay_expectation(label: str) -> bool:
    """What the applicant wants to earn; never what they earn now."""
    text = normalize_label(label).replace("not limited to", "")
    return bool(_PAY.search(text) and _WANTED.search(text)) and not _NOT_EXPECTED.search(text)


def asks_if_in_range(label: str) -> bool:
    """Whether the posted range is acceptable, which its top always is."""
    return is_pay_expectation(label) and bool(_IN_THE_RANGE.search(normalize_label(label)))


def pay_amount(text: str) -> str:
    """The yearly amount in a model's answer, or "" when it is not one amount that could be a wage."""
    hits = re.findall(r"\d{1,3}(?:,\d{3})+|\d{4,}|\d{2,3}(?= ?[kK]\b)", text)
    if len(hits) != 1 or len(text) > 60:
        return ""
    amount = int(hits[0].replace(",", "")) * (1000 if len(hits[0]) < 4 else 1)
    named = re.search(r"\b[A-Z]{3}\b", text)
    code = named.group() if named else ""
    if not _LEAST <= amount <= _MOST:
        return ""
    return f"{'$' if code in ('', *_WORDS) else ''}{amount:,} {code}".strip()


def _currency(line: str, start: int, end: int) -> str:
    """The currency of one range: from its own words, then what stands around it, then the line."""
    for text in (line[start:end], line[end:end + 22], line[max(0, start - 60):start], line):
        named = [code for code, words in _WORDS.items() if words.search(text)]
        if _OTHER_MONEY.search(text):
            return "other"
        if named:
            return named[0] if len(named) == 1 else "unclear"
    return ""


def top_of_range(posting: str, country: str | None) -> str:
    """"$175,000 CAD": the highest yearly base pay the posting offers in this country, or "" when it names none."""
    home = _CURRENCY.get(country or "")
    if home is None:
        return ""
    found: list[tuple[str, int]] = []
    for line in posting.splitlines():
        for hit in _RANGE.finditer(line):
            low, high = (int(n.replace(",", "")) * (1000 if k else 1) for n, k in (hit.group(1, 2), hit.group(3, 4)))
            money = re.search(r"[$€£]|\b(?:CAD|USD)\b", line[max(0, hit.start() - 4):hit.end() + 5])
            around = line[max(0, hit.start() - 45):hit.start()] + " " + line[hit.end():hit.end() + 12]
            around = _BONUS_INSIDE.sub("", around)
            if money and _LEAST <= low <= high <= _MOST and not _NOT_BASE.search(around):
                found.append((_currency(line, hit.start(), hit.end()), high))
    said = [high for code, high in found if code == home]
    if not said and all(code == "" for code, _ in found):  # a bare "$" is the country's own when nothing says otherwise
        said = [high for _, high in found]
    return f"${max(said):,} {home}" if said else ""
