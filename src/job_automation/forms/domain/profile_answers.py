"""Deterministic answers to profile-derived questions. Pure: no I/O, no model calls.

Legal classes (sponsorship, work authorization) are fail-closed: no unambiguous option, no profile, no asked
country or no confirmed entry for it means no value. Neither answer is ever a default.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

import pycountry

from job_automation.candidate.domain.models import Candidate
from job_automation.candidate.domain.work_auth import confirmed_authorizations
from job_automation.forms.domain.fill import (
    asks_without_sponsorship,
    country_codes,
    is_user_only,
    legal_value,
)
from job_automation.forms.domain.page import FormField
from job_automation.forms.domain.validate import match_option

QuestionClass = Literal[
    "sponsorship",
    "work_authorization",
    "country",
    "region",
    "location",
    "previous_employment",
    "preferred_name",
    "learn_source",
    "pronouns",
]
Polarity = Literal["affirmative", "negative", "decline"]
PRONOUNS_DECLINED = "decline"  # stored in ApplicationProfile.pronouns when the user declined to share

_CLASS_TABLE: tuple[tuple[QuestionClass, re.Pattern[str]], ...] = (
    ("sponsorship", re.compile(r"sponsor|\bvisa\b")),
    (
        "work_authorization",
        re.compile(
            r"authori[sz]ed|legally|eligible to work|right to work|work permit|"
            r"(work|employment) authori[sz]ation|authori[sz]ation to work|employment eligibility"
        ),
    ),
    (
        "previous_employment",
        re.compile(
            r"previously (been )?(employed|worked)|former(ly)? (employee|employed)|"
            r"(ever )?(been )?employed (by|at|with)|worked (for|at|with) .{0,40}before"
        ),
    ),
    ("preferred_name", re.compile(r"preferred (first )?name|nickname|name you (go|like)")),
    ("learn_source", re.compile(r"(hear|heard|learn|learned|find|found) (about|of)\b|how did you (hear|find|learn)")),
    ("pronouns", re.compile(r"\bpronouns?\b")),
    ("country", re.compile(r"\bcountry\b")),
    (
        "region",  # "please state your ..." is the verb, not the address field
        re.compile(r"\b(province|region)\b|(?<!please )\bstate\b(?! (your|why|the|any|whether|if|how|what|when)\b)"),
    ),
    ("location", re.compile(r"\b(location|city)\b")),
)
_DECLINE = re.compile(r"prefer not|decline|do not wish|don'?t wish|rather not|not to (say|answer|disclose)")
_NEGATIVE = re.compile(
    r"^(no|not|never)\b|\b(i|we) (will|do|am|have|would|did) not\b|"
    r"\b(i|we) (haven'?t|hadn'?t|don'?t|won'?t|am not|never)\b|\bnever\b|\bhave not\b"
)
_AFFIRMATIVE = re.compile(r"^yes\b|^(i|we) (will|do|have|am|would|did|require)\b|\brequire\b")
_LEGAL_SUFFIX = {"inc", "llc", "ltd", "corp", "gmbh"}
_JOB_BOARD_WORDS = ("job board", "website", "online")


@dataclass(frozen=True, slots=True)
class AuthFact:
    country: str  # ISO 3166-1 alpha-2
    requires_sponsorship: bool | None
    authorized: bool


@dataclass(frozen=True, slots=True)
class ProfileFacts:
    first_name: str | None
    country: str | None
    region: str | None
    city: str | None
    authorizations: tuple[AuthFact, ...]
    employers: tuple[str, ...]
    pronouns: str | None
    profile_present: bool


@dataclass(frozen=True, slots=True)
class Resolution:
    field_id: str
    value: str | None
    qclass: QuestionClass
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class PostingContext:
    employer: str
    title: str
    country: str | None
    source: str | None
    summary: str


def is_ambiguous(field: FormField, resolution: Resolution) -> bool:
    """The resolver owns this choice question but could not tell which option says it."""
    reason = resolution.reason or ""
    return bool(field.options) and reason.endswith("_option_ambiguous")


def classify_question(label: str) -> QuestionClass | None:
    if is_user_only(label):
        return None
    text = " ".join(label.casefold().split())
    return next((name for name, pattern in _CLASS_TABLE if pattern.search(text)), None)


def _iso(value: str) -> str | None:
    text = value.strip()
    if not text:
        return None
    country = (
        pycountry.countries.get(alpha_2=text.upper())
        or pycountry.countries.get(alpha_3=text.upper())
        or pycountry.countries.get(name=text)
        or pycountry.countries.get(common_name=text)
    )
    return country.alpha_2 if country is not None else None


def asked_country(label: str, posting_country: str | None) -> str | None:
    """The one country the label names, else the posting country, else None. Several named countries -> None."""
    named = country_codes(label)
    if len(named) == 1:
        return named[0]
    if named or re.search(r"\([A-Z]{2}\)", label):  # "(CA)" may be a state code, not a country
        return None
    return _iso(posting_country) if posting_country else None


def option_polarity(text: str) -> Polarity | None:
    normal = " ".join(text.casefold().split())
    if _DECLINE.search(normal):
        return "decline"
    if _NEGATIVE.search(normal):
        return "negative"
    if _AFFIRMATIVE.search(normal):
        return "affirmative"
    return None


def profile_facts(candidate: Candidate) -> ProfileFacts:
    info = candidate.personal_info
    location = info.location
    profile = candidate.application_profile
    auths = tuple(
        AuthFact(e.country_code, e.requires_sponsorship, e.authorized) for e in confirmed_authorizations(profile)
    )
    return ProfileFacts(
        first_name=info.first_name,
        country=location.country if location else None,
        region=location.region if location else None,
        city=location.city if location else None,
        authorizations=auths,
        employers=tuple(e.company for e in candidate.employment),
        pronouns=profile.pronouns,
        profile_present=True,
    )


def _employer_key(name: str) -> str:
    tokens = re.sub(r"[^\w\s]", " ", name.casefold()).split()
    while tokens and tokens[-1] in _LEGAL_SUFFIX:
        tokens.pop()
    return " ".join(tokens)


_ABOUT_APPLICANT = re.compile(
    r"^(?:(?:have|did) you (?:(?:ever|previously|formerly) )*(?:been )?(?:(?:previously|formerly) )?"
    r"(?:employed|worked)|are you (?:an? )?(?:(?:current|former) (?:or (?:current|former) )?)|"
    r"were you (?:(?:ever|previously|formerly) )?(?:employed|worked)|(?:previously|formerly) (?:employed|worked))\b"
)
_NOT_AN_ADDRESS = re.compile(
    r"prefer|relocat|willing|\brights?\b|authori[sz]|eligib|sponsor|visa|^(?:are|do|does|will|would|can|is|have) "
)
_NOT_WHERE_YOU_LIVE = re.compile(r"\b(home|origin\w*|born|birth|citizen\w*|national\w*|passport|grew|leav\w*)\b")
_OTHER_PEOPLE = re.compile(r"\b(family|relative\w*|spouse|partner|friend\w*|anyone|someone|related|member|know)\b")


def _asks_about_applicant(label: str, employer: str) -> bool:
    """"Have you worked here?" and nothing else: not a relative's job, not experience with a tool."""
    text = " ".join(label.casefold().split())
    words = _employer_key(employer).split()
    here = [r"here", r"us", r"our company", r"this company", *([re.escape(words[0])] if words else [])]
    return bool(
        _ABOUT_APPLICANT.search(text)
        and not _OTHER_PEOPLE.search(text)
        and re.search(rf"\b(?:{'|'.join(here)})\b", text)
    )


def _pick(field: FormField, qclass: QuestionClass, wanted: Polarity) -> Resolution:
    hits = [o for o in field.options if option_polarity(o) == wanted]
    if len(hits) == 1:
        return Resolution(field.id, hits[0], qclass)
    return Resolution(field.id, None, qclass, f"{qclass}_option_ambiguous")


def _legal(field: FormField, qclass: QuestionClass, facts: ProfileFacts, posting: PostingContext | None) -> Resolution:
    if not facts.profile_present:
        return Resolution(field.id, None, qclass, "profile_missing")
    country = asked_country(field.label, posting.country if posting else None)
    if country is None:
        return Resolution(field.id, None, qclass, "asked_country_unknown")
    entry = next((a for a in facts.authorizations if a.country == country), None)
    answer = None if entry is None else legal_value(field.label, entry.authorized, entry.requires_sponsorship)
    if answer is None:  # never a default: the user answers
        return Resolution(field.id, None, qclass, "authorization_unconfirmed")
    if asks_without_sponsorship(field.label) and not all(
        re.match(r"(yes|no)\b", o.casefold()) or option_polarity(o) == "decline" or not o.strip()
        for o in field.options
    ):  # "I will not require ..." reads as a negative here while meaning yes
        return Resolution(field.id, None, qclass, f"{qclass}_option_ambiguous")
    return _pick(field, qclass, "affirmative" if answer else "negative")


def _choice(field: FormField, qclass: QuestionClass, value: str | None) -> Resolution | None:
    if not value:
        return None
    if not field.options:
        return Resolution(field.id, value, qclass)
    chosen = match_option(value, field.options)
    return Resolution(field.id, chosen, qclass, None if chosen else "no_matching_option")


def _country(field: FormField, value: str | None) -> Resolution | None:
    """A stored ISO code (CA) must reach the long option text (Canada) of a 250-entry list."""
    code = _iso(value) if value else None
    country = pycountry.countries.get(alpha_2=code) if code else None
    if country is None or not field.options:
        return _choice(field, "country", value)
    names = (country.name, getattr(country, "common_name", None), getattr(country, "official_name", None))
    for name in (n for n in names if n):
        chosen = match_option(name, field.options)
        if chosen is not None:
            return Resolution(field.id, chosen, "country")
    return Resolution(field.id, None, "country", "no_matching_option")


def _learn_source(field: FormField, posting: PostingContext | None) -> Resolution | None:
    source = posting.source if posting else None
    if not field.options:
        return Resolution(field.id, source, "learn_source") if source else None
    chosen = match_option(source, field.options) if source else None
    if chosen is None:
        boards = [o for o in field.options if any(w in o.casefold() for w in _JOB_BOARD_WORDS)]
        chosen = boards[0] if boards else match_option("other", field.options)
    return Resolution(field.id, chosen, "learn_source", None if chosen else "no_matching_option")


def _pronouns(field: FormField, facts: ProfileFacts) -> Resolution | None:
    if facts.pronouns is None:
        return None
    if facts.pronouns == PRONOUNS_DECLINED:
        declines = [o for o in field.options if option_polarity(o) == "decline"]
        value = declines[0] if len(declines) == 1 else None
        return Resolution(field.id, value, "pronouns", None if value else "pronouns_declined")
    return _choice(field, "pronouns", facts.pronouns)


def _residence_country(field: FormField, facts: ProfileFacts) -> Resolution | None:
    if _NOT_WHERE_YOU_LIVE.search(field.label.casefold()):
        return None  # "home country" is not the country of the address
    return _country(field, facts.country)


def _location(field: FormField, facts: ProfileFacts) -> Resolution | None:
    label = field.label.casefold()
    if _NOT_AN_ADDRESS.search(label):
        return None  # a preference or a question that only mentions a location is not the current address
    if re.search(r"\bcity\b", label) and not re.search(r"\blocation\b", label):
        return _choice(field, "location", facts.city)
    return _choice(field, "location", ", ".join(p for p in (facts.city, facts.region, facts.country) if p))


def _previous_employment(field: FormField, facts: ProfileFacts, posting: PostingContext | None) -> Resolution | None:
    if posting is None or not field.options or not _asks_about_applicant(field.label, posting.employer):
        return None
    worked = _employer_key(posting.employer) in {_employer_key(e) for e in facts.employers}
    return _pick(field, "previous_employment", "affirmative" if worked else "negative")


def resolve_field(field: FormField, facts: ProfileFacts, posting: PostingContext | None) -> Resolution | None:
    """Python-owned answer for a profile-derived question, or None when the class is not resolver-owned."""
    qclass = classify_question(field.label)
    if qclass is None:
        return None
    if qclass in ("sponsorship", "work_authorization"):
        return _legal(field, qclass, facts, posting)
    if qclass == "country":
        return _residence_country(field, facts)
    if qclass == "region":
        return _choice(field, qclass, facts.region)
    if qclass == "location":
        return _location(field, facts)
    if qclass == "preferred_name":
        return _choice(field, qclass, facts.first_name)
    if qclass == "pronouns":
        return _pronouns(field, facts)
    if qclass == "learn_source":
        if re.search(r"\bwho\b", field.label.casefold()):
            return None  # a person's name is the owner's to give
        return _learn_source(field, posting)
    return _previous_employment(field, facts, posting)
