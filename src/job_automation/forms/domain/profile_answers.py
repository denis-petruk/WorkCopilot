"""What code answers itself (contacts, links, the signature), the facts a model gets, and what it may not say.

The right to work fails closed: a question about it reaches the model only when the owner has confirmed the answer
for every country it may mean, and an answer against the profile is never typed.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Literal

import pycountry

from job_automation.candidate.domain.facts import months_worked
from job_automation.candidate.domain.models import Candidate, Location, WorkAuthorization
from job_automation.forms.domain.fill import country_codes, is_eeo, is_legal_fact, without_employer
from job_automation.forms.domain.page import FormField
from job_automation.forms.domain.pay import is_pay_expectation
from job_automation.jobs.domain.policies import country_code, normalize_label

Polarity = Literal["affirmative", "negative", "decline"]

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
    today: date = date.min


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


def _fit(field: FormField, value: str | None) -> str | None:
    """A confirmed value as this field takes it: the matching option of a list, or plain text."""
    if not value or field.kind in ("checkbox", "file"):
        return None
    if field.options or field.kind == "select":
        return match_option(value, field.options)
    return value


_WHERE_YOU_ARE = re.compile(  # the home country, or the one chosen in the question before
    r"\bcountry of residence\b|\bcurrent location\b|\byou (?:currently )?(?:reside|live|are located)\b|"
    r"\byou (?:have )?selected\b"
)
_ADDS_A_BASIS = re.compile(  # the profile holds the right to work, not why or how long
    r"\bcitizen|\bpermanent resid|\brefugee|\b(?:hold|have|on|with) an? (?:\w+ )?(?:permit|visa)\b|"
    r"(?<!without )\brestrict|\btemporar|\bexpir|\bif\b|\bbut\b"
)
_TWISTED = re.compile(  # a yes to these does not mean "allowed to work" or "needs a sponsor": left to the owner
    r"\b(?:(?:you|are) not|prevent|restrict(?:ed|ions)|conditions?|expir\w*|limited|obligations?|"
    r"legally (?:able to drive|reside)|on a visa|visa type|been sponsored|"
    r"current employer|employed by|related to|led|(?:and|or) do you|and will you)\b"
)
_WORKED_HERE = re.compile(
    r"\b(?:previously|ever|before|formerly) (?:been )?(?:worked|employed)\b(?! with\b)|"
    r"\b(?:current|former) (?:\S+ ){0,3}employee\b"
)


def confirmed_rights(
    label: str, candidate: Candidate, posting: PostingContext, page: Sequence[FormField]
) -> list[WorkAuthorization]:
    """The confirmed answers for every country this question may mean; none when one of them is missing."""
    asked = without_employer(label, posting.employer)
    legal = [without_employer(f.label, posting.employer) for f in page if is_legal_fact(f.label)]
    named = set(country_codes(asked))
    if not named and _WHERE_YOU_ARE.search(normalize_label(asked)):
        named = {country_code((candidate.personal_info.location or Location()).country or "")}
    elif not named and not any(set(country_codes(other)) - {posting.country} for other in legal):
        named = {posting.country or ""}  # else the form is shared with jobs elsewhere and may mean that country
    known = {entry.country_code: entry for entry in candidate.application_profile.confirmed}
    unclear = re.search(r"\([A-Z]{2}\)", label)  # "(CA)" may be a state
    return [] if unclear or not named <= known.keys() else [known[code] for code in sorted(named)]


def _against_the_right(label: str, answer: str, right: WorkAuthorization) -> bool:
    """The answer does not follow from the two the owner gave: allowed to work there, and needing a sponsor."""
    question, text, said = normalize_label(label), normalize_label(answer), option_polarity(answer)
    free = right.authorized and right.requires_sponsorship is False
    if _ADDS_A_BASIS.search(text) or _TWISTED.search(question):
        return True
    if said not in ("affirmative", "negative"):
        return not free or bool(re.search(r"\bun|\bsponsor|\bnot\b", text))
    if re.search(r"\bwithout\b|\bunrestricted\b|\bany employer\b", question):
        true = free if right.requires_sponsorship is not None else None
    elif re.search(r"\b(?:require|need|sponsor)", question):
        true = right.requires_sponsorship
    else:
        promised = re.search(r"without|any employer|sponsor", text)  # the option also speaks of the other fact
        plain = free and re.search(r"without|any employer|\bnot?\b", text)
        true = None if promised and not plain else right.authorized
    return true is None or (said == "affirmative") is not true


def contradicts_the_profile(
    label: str, answer: str, candidate: Candidate, posting: PostingContext, page: Sequence[FormField] = ()
) -> bool:
    """A model's answer about the right to work, or a past job here, that the profile does not bear out."""
    if is_legal_fact(label):
        rights = confirmed_rights(label, candidate, posting, page)
        return not rights or any(_against_the_right(label, answer, right) for right in rights)
    here = posting.employer.casefold() in {job.company.casefold() for job in candidate.employment}
    asked = _WORKED_HERE.search(normalize_label(label))
    named = answer.casefold() == posting.employer.casefold()  # as an employer of the candidate
    return not here and (named or (bool(asked) and option_polarity(answer) == "affirmative"))


_NUMBER = r"(\d{1,2}(?:\.\d)?)"
_YEARS = re.compile(rf"{_NUMBER} ?(?:\+|plus|or more|or greater)? ?(?:years?|yrs?)\b")


def too_many_years(label: str, answer: str, candidate: Candidate, today: date) -> bool:
    """An answer that claims more years than the whole career, in its own words or by a "yes"."""
    text, said = normalize_label(label), normalize_label(answer)
    months = months_worked([p for e in candidate.employment for p in e.positions], today)
    asked = _YEARS.search(text)
    if months is None or not ("how many years" in text or (asked and "experience" in text)):
        return False
    if asked and re.match(r"yes\b", said):
        return float(asked[1]) > months / 12
    upper = re.search(r"\b(?:less|fewer|under|up to)\b|<", said)
    least = None if upper else re.search(rf"(?<![\w.]){_NUMBER}(?![\w.]*%)", said)
    return least is not None and float(least[1]) > months / 12


_DEGREE = re.compile(r"bachelor|master|doctor|\bph\.?d|\b[bm]\.?(?:sc|a|eng)\b|\bmba\b", re.IGNORECASE)


def candidate_facts(candidate: Candidate, posting: PostingContext) -> tuple[str, ...]:
    """What the profile says for certain, in plain lines: the model answers from these instead of guessing."""
    lines, held = [], [(e.company, p) for e in candidate.employment for p in e.positions]
    paid = [p for _, p in held if not re.search(r"\bintern(?:ship)?\b|\bco-?op\b", p.title, re.IGNORECASE)]
    spans = [(p.title, [p]) for _, p in held]
    for name, jobs in (*spans, ("All jobs together", [p for _, p in held]), ("Without internships", paid)):
        if (months := months_worked(jobs, posting.today)) is not None:
            lines.append(f"{name}: {months / 12:.1f} years")
    for right in candidate.application_profile.confirmed:
        needs = {True: "needs visa sponsorship", False: "needs no visa sponsorship, now or later",
                 None: "whether sponsorship is needed is not known"}[right.requires_sponsorship]
        free = "for any employer, without restriction; " if right.requires_sponsorship is False else ""
        country = pycountry.countries.get(alpha_2=right.country_code).name
        lines.append(f"Right to work in {country}: " + (f"yes; {free}{needs}" if right.authorized else f"no; {needs}"))
    lines.append("Right to work in any other country, and citizenship or residence status anywhere: not known")
    if held:
        company, job = next((h for h in held if h[1].is_current), max(held, key=lambda h: h[1].end_date or ""))
        lines.append(f"{'Current' if job.is_current else 'Last'} job: {job.title} at {company}")
    here = posting.employer.casefold() in {company.casefold() for company, _ in held}
    lines.append(f"Has worked at {posting.employer} before: {'yes' if here else 'no'}")
    for school in candidate.education:
        ended = "expected to finish" if school.end_date_status == "expected" else "finished"
        when = f"{ended} {school.end_date}" if school.end_date else None
        parts = (school.credential, school.program, school.institution, when)
        lines.append("Studied: " + ", ".join(dict.fromkeys(filter(None, parts))))
    if not any(_DEGREE.search(f"{e.credential} {e.program}") for e in candidate.education):
        lines.append("Holds no bachelor's, master's or doctoral degree")
    return (*lines, "Notice period: 0 days",
            "Found this posting on Greenhouse, a job board, and was not referred", f"Today is {posting.today}")


def _country_name(value: str | None, options: Sequence[str]) -> str | None:
    """A stored country ("CA" or "Canada") in the words of a long list."""
    country = pycountry.countries.get(alpha_2=country_code(value or ""))
    names = [getattr(country, key, None) for key in ("name", "common_name", "official_name")]
    return next((name for name in names if name and match_option(name, options)), value)


def _contact(field: FormField, candidate: Candidate) -> str | None:
    """The personal detail or link a short field label names; a whole question is not a field label."""
    info, text = candidate.personal_info, normalize_label(field.label)
    text = " ".join(re.sub(r"^what(?:['’]?s| is) your |\([^)]*\)|\*", " ", text).split()).strip(" :?")
    home = info.location or Location()
    full_name = " ".join(filter(None, (info.first_name, info.last_name)))
    country = _country_name(home.country, field.options) if field.options else home.country
    details = (
        (r"(?:(?:your|legal) )?(?:preferred )?(?:first|given) name|preferred name|nickname", info.first_name),
        (r"(?:(?:your|legal) )?(?:preferred )?(?:last|family) name|surname", info.last_name),
        (r"(?:your )?(?:(?:full|legal) )*name|.*\bsignature\b.*", full_name),
        (r"(?:your )?e-?mail(?: address)?", info.email),
        (r"(?:your )?(?:(?:mobile|cell|contact|primary) )?(?:phone|mobile)(?: number)?", info.phone_number),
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
    links = ((link.type.strip().casefold(), link.url) for link in candidate.links)
    return _fit(field, next((url for kind, url in links if kind and kind in text and len(text) <= 40), None))


def confirmed_answer(field: FormField, candidate: Candidate, posting: PostingContext) -> str | None:
    """What code puts in this field, or None when the model or the owner answers it."""
    if is_legal_fact(field.label) or is_pay_expectation(field.label):
        return None
    if is_eeo(field):
        declines = [option for option in field.options if option_polarity(option) == "decline"]
        return declines[0] if len(declines) == 1 else None
    return _contact(field, candidate)


def page_answers(
    fields: Sequence[FormField], candidate: Candidate, posting: PostingContext
) -> Mapping[str, str | None]:
    """The answer for every field but uploads, by id. A radio group is one question: only its button is ticked."""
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
