"""Answers code gives from the confirmed profile: contacts, links, the law, EEO and the posted pay.

Legal questions fail closed: no known question form, no single asked country, no confirmed entry for it or no one
option that says it means no answer. Neither yes nor no is ever a default there.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Literal

import pycountry

from job_automation.candidate.domain.models import Candidate, Location, WorkAuthorization
from job_automation.candidate.domain.work_auth import confirmed_authorizations
from job_automation.forms.domain.fill import (
    country_codes,
    is_eeo,
    is_legal_fact,
    legal_question,
    legal_value,
    without_employer,
)
from job_automation.forms.domain.page import FormField
from job_automation.forms.domain.pay import is_pay_expectation
from job_automation.jobs.domain.policies import normalize_label

Polarity = Literal["affirmative", "negative", "decline"]
PRONOUNS_DECLINED = "decline"  # stored in ApplicationProfile.pronouns when the user declined to share

_DECLINE = re.compile(r"prefer not|decline|do not wish|don'?t wish|rather not|not to (say|answer|disclose)")
_NEGATIVE = re.compile(
    r"^(no|not|never)\b|\b(i|we) (will|do|am|have|would|did) not\b|"
    r"\b(i|we) (haven'?t|hadn'?t|don'?t|won'?t|am not|never)\b|\bnever\b|\bhave not\b"
)
_AFFIRMATIVE = re.compile(r"^yes\b|^(i|we) (will|do|have|am|would|did|require)\b|\brequire\b")


@dataclass(frozen=True, slots=True)
class PostingContext:
    employer: str
    country: str | None  # ISO code of the one country the posting is for
    source: str = ""  # where the posting was found
    pay: str = ""  # the top of the range posted for this country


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


def _pick(options: Sequence[str], wanted: Polarity) -> str | None:
    """The one option that says it; two that do leave the choice open."""
    hits = [o for o in options if option_polarity(o) == wanted]
    return hits[0] if len(hits) == 1 else None


def _fit(field: FormField, value: str | None) -> str | None:
    """A confirmed value as this field takes it: the matching option of a list, or plain text."""
    if not value or field.kind in ("checkbox", "file"):
        return None
    if field.options or field.kind == "select":
        return match_option(value, field.options)
    return value


def asked_country(label: str, posting_country: str | None) -> str | None:
    """The one country the label names, else the posting's. Several named countries, or a code that may be a
    state ("(CA)"), leave it open."""
    named = country_codes(label)
    if len(named) == 1:
        return named[0]
    return None if named or re.search(r"\([A-Z]{2}\)", label) else posting_country


_MORE = re.compile(r"visa|permit|citizen|resident|restrict|temporar|expir|\bif\b|\bbut\b")
_WORK_RIGHT = re.compile(r"authori[sz]|eligib|entitled|can (?:legally )?work|any employer")


def _true_option(option: str, asks_sponsorship: bool, entry: WorkAuthorization) -> str | None:
    """The option, unless its words say more than the two answers do."""
    text = option.casefold()
    other = re.search("sponsor", text)
    if asks_sponsorship:  # "Yes, I need it for work authorization" says nothing more
        other = None if entry.requires_sponsorship else _WORK_RIGHT.search(text)
    free = entry.authorized and entry.requires_sponsorship is False  # may work here and needs nobody for it
    return None if _MORE.search(text) or (other and not free) else option


def _legal(field: FormField, candidate: Candidate, posting: PostingContext) -> str | None:
    field = field.model_copy(update={"label": without_employer(field.label, posting.employer)})
    country = asked_country(field.label, posting.country)
    facts = confirmed_authorizations(candidate.application_profile)
    entry = next((e for e in facts if e.country_code == country), None)
    answer = None if entry is None else legal_value(field.label, entry.authorized, entry.requires_sponsorship)
    if entry is None or answer is None:
        return None
    if field.kind == "checkbox":
        return "true" if answer else "false"
    if not field.options:
        return None if field.kind == "select" else ("Yes" if answer else "No")
    if legal_question(field.label) == "without_sponsorship" and not all(
        re.match(r"(yes|no)\b", o.casefold()) or option_polarity(o) == "decline" or not o.strip()
        for o in field.options
    ):  # "I will not require ..." reads as a negative here while meaning yes
        return None
    option = _pick(field.options, "affirmative" if answer else "negative")
    return _true_option(option, legal_question(field.label) == "sponsorship", entry) if option else None


def _pronouns(field: FormField, value: str | None) -> str | None:
    """The one option that starts with them: "he/him" is "He / Him" and "He/him/his"."""
    if value in (None, PRONOUNS_DECLINED):  # nobody is asked and nothing is guessed from a name
        return _pick(field.options, "decline")
    if not value or not field.options:
        return _fit(field, value)
    said = re.findall(r"\w+", value.casefold())
    hits = [o for o in field.options if said and re.findall(r"\w+", o.casefold())[: len(said)] == said]
    return hits[0] if len(hits) == 1 else None


def _country_name(value: str | None, options: Sequence[str]) -> str | None:
    """A stored country ("CA" or "Canada") in the words of a long list."""
    try:
        country = pycountry.countries.lookup((value or "").strip())
    except LookupError:
        return value
    names = [getattr(country, key, None) for key in ("name", "common_name", "official_name")]
    return next((name for name in names if name and match_option(name, options)), value)


def _contact(field: FormField, candidate: Candidate) -> str | None:
    """The personal detail or link a short field label names; a whole question is not a field label."""
    info, text = candidate.personal_info, normalize_label(field.label)
    text = " ".join(re.sub(r"\([^)]*\)|\*", " ", text).split()).strip(" :?")
    home = info.location or Location()
    born = info.date_of_birth.isoformat() if info.date_of_birth else None
    country = _country_name(home.country, field.options) if field.options else home.country
    details = (
        (r"(?:(?:your|legal) )?(?:preferred )?(?:first|given) name|preferred name|nickname", info.first_name),
        (r"(?:(?:your|legal) )?(?:preferred )?(?:last|family) name|surname", info.last_name),
        (r"(?:your )?(?:(?:full|legal) )*name", " ".join(filter(None, (info.first_name, info.last_name)))),
        (r"(?:your )?e-?mail(?: address)?", info.email),
        (r"(?:your )?(?:(?:mobile|cell|contact|primary) )?(?:phone|mobile)(?: number)?", info.phone_number),
        (r"date of birth|birth ?date|dob", born),
        (r"street address|address line 1", home.street),
        (r"address line 2", home.unit),
        (r"(?:postal|zip)(?: ?/ ?(?:postal|zip))? code|postcode", home.postal_code),
        (r"city", home.city),
        (r"(?:state|province|region)(?: ?/ ?(?:state|province|region))?", home.region),
        (r"(?:current )?country(?: of residence)?", country),
        (r"(?:your )?(?:current )?location", ", ".join(filter(None, (home.city, home.region, home.country)))),
    )
    for pattern, value in details:
        if re.fullmatch(pattern, text):
            return _fit(field, value)
    if len(text) > 40:
        return None
    links = ((link.type.strip().casefold(), link.url) for link in candidate.links)
    return _fit(field, next((url for kind, url in links if kind and kind in text), None))


def shown_to_owner(label: str) -> bool:
    """Code answers more than the owner said in so many words, so the owner is shown the answer."""
    return is_legal_fact(label) or is_pay_expectation(label)


def confirmed_answer(field: FormField, candidate: Candidate, posting: PostingContext) -> str | None:
    """What the confirmed profile puts in this field, or None when code has no answer."""
    if is_pay_expectation(field.label):
        return posting.pay or None if field.kind in ("text", "textarea") and not field.options else None
    if is_legal_fact(field.label):
        return _legal(field, candidate, posting)
    if is_eeo(field.label):
        return _pick(field.options, "decline")
    if re.search(r"\bpronouns?\b", normalize_label(field.label)):
        return _pronouns(field, candidate.application_profile.pronouns)
    return _contact(field, candidate)


def page_answers(
    fields: Sequence[FormField], candidate: Candidate, posting: PostingContext
) -> Mapping[str, str | None]:
    """The answer for every field but uploads, by id. A radio group is one question: only its button is ticked."""
    legal = [without_employer(f.label, posting.employer) for f in fields if is_legal_fact(f.label)]
    if any(set(country_codes(label)) - {posting.country} for label in legal):
        # A form shared with jobs elsewhere: "do you need sponsorship?" may mean that other country.
        posting = replace(posting, country=None)
    answers: dict[str, str | None] = {}
    for field in fields:
        if field.kind == "file":
            continue
        question, _, option = field.label.rpartition(" — ") if field.group else (field.label, "", "")
        asked = field
        if field.group:
            offered = tuple(f.label.rpartition(" — ")[2] for f in fields if f.group == field.group)
            asked = field.model_copy(update={"label": question, "kind": "select", "options": offered})
        value = confirmed_answer(asked, candidate, posting)
        answers[field.id] = value if not field.group else ("true" if value and value == option else None)
    return answers
