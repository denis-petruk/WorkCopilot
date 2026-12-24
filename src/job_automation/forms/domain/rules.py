"""What code answers by fixed rules: legal status, agreements, the start date. No model is asked about these.

What the owner confirmed or their résumé states always wins. An answer that only follows from a rule is marked as
assumed, and the owner sees it before Submit. No answer fits for certain: the field stays empty.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Literal

from job_automation.candidate.domain.models import Candidate, WorkAuthorization, home_country
from job_automation.forms.domain.fill import AGREEMENT, CONTACT_EMPLOYER, EXAMPLE, is_legal_fact, without_employer
from job_automation.forms.domain.page import FormField
from job_automation.jobs.domain.policies import normalize_label
from job_automation.shared.countries import country_code, country_codes, country_name

Polarity = Literal["affirmative", "negative", "decline"]

_DECLINE = re.compile(r"prefer not|decline|do not wish|don['’]?t wish|rather not|not to (say|answer|disclose)")
_NEGATIVE = re.compile(
    r"^(no|not|never)\b|\b(i|we) (will|do|am|have|would|did) not\b|"
    r"\b(i|we) (haven'?t|hadn'?t|don'?t|won'?t|am not|never)\b|\bnever\b|\bhave not\b"
)
_AFFIRMATIVE = re.compile(r"^yes\b|^(i|we) (will|do|have|am|would|did|require)\b|\brequire\b")


@dataclass(frozen=True, slots=True)
class PostingContext:
    employer: str
    country: str | None  # ISO code of the one country the posting is for
    today: date = date.min


@dataclass(frozen=True, slots=True)
class Answer:
    value: str
    assumed: bool = False  # it follows from a rule; neither the owner nor the résumé said it


def match_option(value: str, options: Sequence[str]) -> str | None:
    """Normalized exact match, else a unique normalized prefix. Never fuzzy."""
    wanted, offered = normalize_label(value), [normalize_label(option) for option in options]
    if not wanted:
        return None
    if wanted in offered:
        return options[offered.index(wanted)]
    hits = [option for option, text in zip(options, offered, strict=True) if text.startswith(wanted)]
    return hits[0] if len(hits) == 1 else None


def option_polarity(text: str) -> Polarity | None:
    normal = " ".join(text.casefold().split())
    if _DECLINE.search(normal):
        return "decline"
    if _NEGATIVE.search(normal):
        return "negative"
    return "affirmative" if _AFFIRMATIVE.search(normal) else None


def _only(options: Sequence[str]) -> str | None:
    return options[0] if len(options) == 1 else None


def declined(options: Sequence[str]) -> str | None:
    return _only([option for option in options if option_polarity(option) == "decline"])


def citizenships(candidate: Candidate) -> list[str]:
    return [country_code(name) for name in (candidate.personal_info.citizenship or "").split(",") if name.strip()]


def right_in(code: str, candidate: Candidate) -> WorkAuthorization:
    """What the owner confirmed for this country, else what follows from living there or being its citizen."""
    for entry in candidate.application_profile.confirmed:
        if entry.country_code == code:
            return entry
    free = code in (home_country(candidate.personal_info), *citizenships(candidate))
    return WorkAuthorization(
        country_code=code, authorized=free, requires_sponsorship=not free, source="assumed", confirmed_at=datetime.min
    )


# --- which country a question means ------------------------------------------------------------------------------

_AT_HOME = re.compile(
    r"\bcountry of residence\b|\bcurrent location\b|\byou (?:currently )?(?:reside|live|are (?:located|based))\b"
)
_AT_THE_JOB = re.compile(r"\b(?:country|location)\b.*\b(?:job|role|position|offer|posted|posting|appl\w+)\b")
_UNCLEAR = re.compile(r"\([A-Z]{2}\)|\b(?:EU|EEA|European Union|Europe|Schengen)\b")  # "(CA)" may be a state


def _countries(label: str, earlier: Sequence[str], candidate: Candidate, posting: PostingContext) -> list[str]:
    """Every country meant. A bare "Do you need sponsorship?" means the one the question before it named."""
    asked = without_employer(label, posting.employer)
    named, text = country_codes(asked), normalize_label(asked)
    if _UNCLEAR.search(asked):
        return []
    if _AT_THE_JOB.search(text) and posting.country and (not named or posting.country in named):
        return [posting.country]
    if not named and _AT_HOME.search(text):
        named = [home_country(candidate.personal_info)]
    before = (country_codes(without_employer(other, posting.employer)) for other in reversed(earlier))
    return [code for code in named or next(filter(None, before), [posting.country or ""]) if code]


# --- the right to work -------------------------------------------------------------------------------------------

_ADDS_A_BASIS = re.compile(  # nobody told us why or how long the owner may work there
    r"\bpermanent resid|\brefugee|\bof a country\b|\bvalid visa\b|"
    r"\b(?:hold|have|on|with|valid) an? (?:\w+ )?(?:permit|visa)\b|"
    r"(?<!without )\brestrict|\btemporar|\bexpir|\bif\b|\bbut\b"
)
_TWISTED = re.compile(  # a yes to these does not mean "allowed to work" or "needs a sponsor": left to the owner
    r"\b(?:(?:you|are|will you) not|prevent|restrict(?:ed|ions)|conditions?|expir\w*|limited|obligations?|"
    r"legally (?:able to drive|reside)|(?:on|hold|have) an? (?:\w+ ){0,3}(?:visa|h-?1b)|visa (?:type|sponsor)\b|"
    r"(?:require|need|hold) an? (?:\w+ ){0,2}permit|been (?:sponsored|refused)|tn visa|status in|"
    r"current employer|employed by|related to|led|(?:and|or) do you|and will you)\b"
)


def _claims(text: str, right: WorkAuthorization) -> bool | None:
    """Whether the profile bears a statement about the right to work out; None when it says nothing about that."""
    needs = right.requires_sponsorship
    if re.search(r"\bwithout\b|\bunrestricted\b|\bunlimited\b|\bany employer\b", text):
        return False if not right.authorized else None if needs is None else not needs
    if re.search(r"\b(?:requir(?:e|es|ing)|need|sponsor\w*|assist\w*)\b|sponsorship requirement", text):
        return needs
    return right.authorized if re.search(r"authori[sz]|eligib|entitle|right|allow|able|permit|legally", text) else None


def _fits(question: str, option: str, right: WorkAuthorization, citizen: bool) -> bool:
    """The option is true for certain: its yes or no, and whatever it adds."""
    text = normalize_label(option).replace("citizen or permanent resident", "citizen")
    if _ADDS_A_BASIS.search(text) or ("citizen" in text and not citizen):
        return False
    word = re.match(r"(yes|no)\b\W*", text)
    rest = text[word.end():] if word else text
    claimed = _claims(rest, right)
    true = None if claimed is None else claimed is not bool(re.search(r"\bnot\b|n['’]t\b|\bno\b", rest))
    if word is None:
        return bool(true or (citizen and "citizen" in text))
    return _claims(question, right) is (word[1] == "yes") and true is not False


def _legal(field: FormField, named: list[str], candidate: Candidate) -> Answer | None:
    text = " ".join(EXAMPLE.sub(" ", normalize_label(field.label)).split())
    mine = citizenships(candidate)
    if re.search(r"\b(?:what|which|in what) countr(?:y|ies)\b", text) and not field.options:
        rights = [right_in(c, candidate) for c in dict.fromkeys((home_country(candidate.personal_info), *mine))]
        rights += [r for r in candidate.application_profile.confirmed if r not in rights]
        free = [country_name(r.country_code) for r in rights if r.authorized and r.requires_sponsorship is False]
        return Answer(", ".join(free), any(r.source == "assumed" for r in rights)) if free else None
    rights = [right_in(code, candidate) for code in named]
    if not rights or _TWISTED.search(text) or text.count("?") > 1:
        return None
    fitting = [
        option for option in field.options or ("Yes", "No")
        if all(_fits(text, option, right, right.country_code in mine) for right in rights)
    ]
    chosen = _only(fitting)
    return Answer(chosen, any(right.source == "assumed" for right in rights)) if chosen else None


# --- citizenship and protected status ----------------------------------------------------------------------------

_STATUS = re.compile(
    r"\bcitizen(?:s|ship)?\b(?! developer)|\bnationalit|\bpermanent residen|\bgreen card|\bu\.?s\.? person\b|"
    r"\bprotected person|\brefugee|\basylum|\bexport control|\bitar\b|\bcontrolled goods"
)
_US_LAW = re.compile(r"\bgreen card|\bexport control|\bitar\b")


def _status(field: FormField, named: list[str], candidate: Candidate) -> Answer | None:
    """Citizen of the country asked about: yes. No right to work there: no. Living there as a foreigner: unknown."""
    text, mine = normalize_label(field.label), citizenships(candidate)
    if "visa" in text and "person" not in text:  # which passport opens which visa is not our call
        return None
    yes_no = {word for option in field.options if (word := re.match(r"(yes|no)\b", normalize_label(option)))}
    if not yes_no and re.search(r"citizenship|nationalit", text):
        found = [match_option(country_name(code), field.options) for code in mine]
        value = _only(list(filter(None, found))) if field.options else ", ".join(map(country_name, mine))
        if value or mine:
            return Answer(value) if value else None
        return Answer(said, True) if (said := declined(field.options)) else None
    only_citizens = bool(mine) and not re.search(r"residen|person|green card|refugee|asyl|control|itar", text)
    counts = not re.search(r"residen|green card|refugee", text) or "citizen" in text
    each = [
        counts or None if code in mine
        else False if only_citizens or not right_in(code, candidate).authorized else None
        for code in named
    ]
    one_of = bool(re.search(r"\bfollowing\b|\bor\b", text))
    true = each[0] if len(set(each)) == 1 else True if one_of and True in each else None
    if true is None:
        return None
    if yes_no:
        return _yes_no(field, true, assumed=not mine)
    wanted = [o for o in field.options if re.search(r"\bcitizen" if true else r"^none\b", normalize_label(o))]
    return Answer(only, not mine) if (only := _only(wanted)) else None


# --- agreements, the current employer, the start date ------------------------------------------------------------

_START = re.compile(
    r"\bnotice period\b|\b(?:when|how soon|earliest|soonest|available|availability|desired|preferred|expected)\b"
    r".{0,40}\bstart(?:ing)?\b|^(?:possible )?start date$|\bmonth\b.*\bstart\b|\bstarting month\b"
)


def _yes_no(field: FormField, true: bool, *, assumed: bool) -> Answer | None:
    """The one option that says it and adds nothing, or the bare word in a text field."""
    word = "Yes" if true else "No"
    chosen = match_option(word, field.options) if field.options else word if field.kind != "checkbox" else None
    return Answer(chosen, assumed) if chosen else None


def rule_answer(
    field: FormField, earlier: Sequence[str], candidate: Candidate, posting: PostingContext
) -> Answer | None:
    """The answer to a question of these topics, or None. ``earlier`` are the legal questions above it."""
    text, stated = EXAMPLE.sub(" ", normalize_label(field.label)).strip(" *:?"), candidate.application_profile
    if _STATUS.search(text) and ("sponsor" not in text or "person" in text):
        named = country_codes(field.label) or (["US"] if _US_LAW.search(text) else [posting.country or ""])
        return _status(field, list(filter(None, named)), candidate)
    if re.search(r"\b(?:will|can|able)\b.*\bi-?9\b|\bi-?9\b.*\b(?:will|can|able)\b", text):
        right = right_in("US", candidate)
        return _yes_no(field, right.authorized, assumed=right.source == "assumed")
    if is_legal_fact(field.label):
        return _legal(field, _countries(field.label, earlier, candidate, posting), candidate)
    if AGREEMENT.search(text):
        return _yes_no(field, stated.bound_by_agreement is True, assumed=stated.bound_by_agreement is None)
    if CONTACT_EMPLOYER.search(text):
        return _yes_no(field, stated.contact_employer is not False, assumed=stated.contact_employer is None)
    if re.search(r"\bgpa\b|grade point average", text):
        blank = [o for o in field.options if re.search(r"\bn/?a\b|not applicable", normalize_label(o))]
        value = _only(blank) or declined(field.options) if field.options else "N/A"
        return Answer(value, True) if value else None
    if _START.search(text) and not field.options and field.kind != "checkbox":
        days = stated.notice_days or 0
        soon = f"In {days} days" if days else "Immediately"
        first = posting.today + timedelta(days)
        value = f"{first:%B %Y}" if "month" in text else str(first) if "date" in text else soon
        value = value if "start" in text else f"{days} days"
        return Answer(value, stated.notice_days is None)
    return None
