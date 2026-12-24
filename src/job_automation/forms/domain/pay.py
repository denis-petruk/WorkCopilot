"""Pay questions: what the applicant wants to earn, as the model reads it from the posting or estimates it."""

from __future__ import annotations

import re

from job_automation.jobs.domain.policies import normalize_label

_LEAST, _MOST = 5_000, 50_000_000  # a yearly wage in any currency, not a headcount

_PAY = re.compile(r"\b(?:salar(?:y|ies)|compensation|pay|wages?|remuneration|ctc)\b")
_WANTED = re.compile(r"\b(?:expect\w*|desired?|target|requirements?|looking for|seeking|range|band)\b")
_NOT_EXPECTED = re.compile(  # what I earn or earned, the least I would take, and other kinds of pay
    r"\b(?:(?:current|present|previous|last|past)(?! (?:\w+ )?(?:expect|requirement|desired))|history|minimum|lowest|"
    r"least|hourly|per hour|daily|day rate|equity|bonus|commission|overtime|certify|confirm|acknowledge|understand|"
    r"above|exceeds?|outside|higher|more than|not)\b"
)
def is_pay_expectation(label: str) -> bool:
    """What the applicant wants to earn; never what they earn now."""
    text = normalize_label(label).replace("not limited to", "")
    return bool(_PAY.search(text) and _WANTED.search(text)) and not _NOT_EXPECTED.search(text)


def pay_amount(text: str) -> str:
    """The yearly amount in a model's answer, or "" when it is not one amount that could be a wage."""
    hits = re.findall(r"\d{1,3}(?:,\d{3})+|\d{4,}|\d{2,3}(?= ?[kK]\b)", text)
    if len(hits) != 1 or len(text) > 60:
        return ""
    amount = int(hits[0].replace(",", "")) * (1000 if len(hits[0]) < 4 else 1)
    named = re.search(r"\b[A-Z]{3}\b", text)
    code = named.group() if named else ""
    dollar = "$" if "$" in text or code in ("CAD", "USD") else ""
    if not _LEAST <= amount <= (_MOST // 50 if dollar else _MOST):
        return ""
    return f"{dollar}{amount:,} {code}".strip()
