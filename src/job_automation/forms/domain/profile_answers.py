"""What code puts in a field (contacts, links, the signature), the facts a model gets, and what it may not say."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date, timedelta

from job_automation.candidate.domain.facts import facts_for_matching, months_worked
from job_automation.candidate.domain.models import Candidate, Education, Location, Position, home_country
from job_automation.forms.domain.fill import is_eeo, without_employer
from job_automation.forms.domain.page import FormField
from job_automation.forms.domain.pay import is_pay_expectation
from job_automation.forms.domain.rules import (
    Answer,
    PostingContext,
    declined,
    match_option,
    option_polarity,
    rule_answer,
)
from job_automation.jobs.domain.policies import normalize_label
from job_automation.shared.countries import country_name, region_name


def _fit(field: FormField, value: str | None) -> str | None:
    """A confirmed value as this field takes it: the matching option of a list, or plain text."""
    if not value or field.kind in ("checkbox", "file"):
        return None
    if field.options or field.kind == "select":
        return match_option(value, field.options)
    return value


_WORKED_HERE = re.compile(
    r"\b(?:previously|ever|before|formerly) (?:been )?(?:worked|employed)\b(?! with\b)|"
    r"\b(?:current|former) (?:\S+ ){0,3}employee\b"
)


def contradicts_the_profile(label: str, answer: str, candidate: Candidate, posting: PostingContext) -> bool:
    """A model's answer that names a past job at the hiring company which the profile does not hold."""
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


def _latest_job(candidate: Candidate) -> tuple[str, Position] | None:
    held = [(e.company, p) for e in candidate.employment for p in e.positions]
    current = next((h for h in held if h[1].is_current), None)
    return current or max(held, key=lambda h: h[1].end_date or "", default=None)


def candidate_facts(candidate: Candidate, posting: PostingContext) -> tuple[str, ...]:
    """What the profile says for certain, in plain lines: the model answers from these instead of guessing."""
    lines = [f"Can start on {posting.today + timedelta(candidate.application_profile.notice_days or 0)}"]
    paid = [p for e in candidate.employment for p in e.positions
            if not re.search(r"\bintern(?:ship)?\b|\bco-?op\b", p.title, re.IGNORECASE)]
    if (months := months_worked(paid, posting.today)) is not None:
        lines.append(f"Work without internships: {months / 12:.1f} years")
    if latest := _latest_job(candidate):
        company, job = latest
        lines.append(f"{'Current' if job.is_current else 'Last'} job: {job.title} at {company}")
    here = posting.employer.casefold() in {job.company.casefold() for job in candidate.employment}
    lines.append(f"Has worked at {posting.employer} before: {'yes' if here else 'no'}")
    for school in candidate.education:
        ended = "expected to finish" if school.end_date_status == "expected" else "finished"
        when = f"{ended} {school.end_date}" if school.end_date else None
        parts = (school.credential, school.program, school.institution, when)
        lines.append("Studied: " + ", ".join(dict.fromkeys(filter(None, parts))))
    if not any(_DEGREE.search(f"{e.credential} {e.program}") for e in candidate.education):
        lines.append("Holds no bachelor's, master's or doctoral degree")
    return (*facts_for_matching(candidate, posting.today), *lines,
            "Found this posting on Greenhouse, a job board, and was not referred", f"Today is {posting.today}")


_LINK = re.compile(r"\b(?:profile|links?|url|website|page)\b|^linkedin$|^github$|^portfolio$")
_HOME_REGION = re.compile(r"\b(?:state|province)\b.*\b(?:live|reside|residence)\b")


def _contact(field: FormField, candidate: Candidate) -> str | None:
    """The personal detail or link a short field label names; a whole question is not a field label."""
    info, text = candidate.personal_info, normalize_label(field.label)
    label = text
    text = re.sub(r"^(?:what(?:['’]?s| is)|please provide) (?:your|the) |\([^)]*\)|\*", " ", text)
    text = " ".join(text.split()).strip(" :?.").removesuffix(" of your primary residence")
    home = info.location or Location()
    full_name = " ".join(filter(None, (info.first_name, info.last_name)))
    code = home_country(candidate.personal_info)
    country = country_name(code) if match_option(country_name(code), field.options) else home.country
    if field.options and _HOME_REGION.search(text):  # "(US) Texas"
        name = region_name(code, home.region or "").casefold()
        return next((o for o in field.options if re.sub(r"^\(\w+\) ", "", normalize_label(o)) == name), None)
    region = region_name(code, home.region or "")  # by its full name in a list: "MO" also starts "Montana"
    region = region if match_option(region, field.options) else home.region or ""
    details = (
        (r"(?:(?:your|legal) )?(?:preferred )?(?:first|given) name|preferred name|nickname", info.first_name),
        (r"(?:(?:your|legal) )?(?:preferred )?(?:last|family) name|surname", info.last_name),
        (r"(?:your )?(?:(?:full|legal) )*(?:first and last )?name|.*\bsignature\b.*", full_name),
        (r"(?:your )?e-?mail(?: address)?", info.email),
        (r"(?:your )?(?:(?:mobile|cell|contact|primary) )?(?:phone|mobile)(?: number)?", info.phone_number),
        (r"street address|address line 1", home.street),
        (r"address line 2", home.unit),
        (r"(?:postal|zip)(?: ?/ ?(?:postal|zip))? code|postcode", home.postal_code),
        (r"city", home.city),
        (r"(?:state|province|region)(?: ?/ ?(?:state|province|region))?", region),
        (r"(?:current )?country(?: of residence)?", country),
        (r"(?:your )?(?:current )?location", ", ".join(filter(None, (home.city, home.region, home.country)))),
    )
    for pattern, value in details:
        if re.fullmatch(pattern, text):
            return _fit(field, value)
    if len(text) > 80 or not (_LINK.search(text) or "github" == text):
        return None
    links = ((link.type.strip().casefold(), link.url) for link in candidate.links)
    return _fit(field, next((url for kind, url in links if kind and kind in label), None))


_HEARD = re.compile(
    r"\bhow did you\b.*\bhear\b|\b(?:how|where) (?:did|have) you\b.*\b(?:learn(?:ed)? (?:about|of)|find)\b.*"
    r"(?:<us>|\b(?:job|role|position|opportunity|opening|employer)\b)"
)
_SOURCES = (  # what is true of this app, the most exact first: it reads the company's own page on Greenhouse
    r"^greenhouse(?! (?:employee|event))",
    r"\bcareers? (?:site|page|website)|\bjobs page|(?:company|<us>(?:['’]s)?) website$",
    r"\b(?:another|other)\W+job (?:board|site)", r"^other$",
)


def _heard(field: FormField, employer: str) -> str | None:
    """Where the app found the posting, for "How did you hear about us?"."""
    if not _HEARD.search(normalize_label(without_employer(field.label, employer))):
        return None
    if not field.options:
        return "The company's careers page on Greenhouse" if field.kind != "checkbox" else None
    texts = [normalize_label(without_employer(option, employer)) for option in field.options]
    hits = ([o for o, text in zip(field.options, texts, strict=True) if re.search(p, text)] for p in _SOURCES)
    return next((found[0] for found in hits if len(found) == 1), None)


def _latest_school(candidate: Candidate) -> Education | None:
    return max(candidate.education, key=lambda e: e.end_date or e.start_date or "", default=None)


def _history(label: str, section: str, candidate: Candidate) -> str | None:
    """The dates of the latest job or school, for the boxes under "Company name" or "School"."""
    latest = _latest_job(candidate)
    entry = (latest[1] if latest else None) if section == "job" else _latest_school(candidate)
    if entry is None:
        return None
    if label == "current role":
        return "true" if isinstance(entry, Position) and entry.is_current else None
    which = re.fullmatch(r"(start|end) date (month|year)", label)
    stored = (entry.start_date if which[1] == "start" else entry.end_date) if which else None
    if not which or not stored:
        return None
    return stored[:4] if which[2] == "year" else date(2000, int(stored[5:7]), 1).strftime("%B") if stored[5:7] else None


def code_answer(
    field: FormField, above: Sequence[FormField], candidate: Candidate, posting: PostingContext
) -> Answer | None:
    """What code puts in this field, or None when the model or the owner answers it."""
    if is_eeo(field):
        value = declined(field.options)
    elif is_pay_expectation(field.label):
        return None
    elif answer := rule_answer(field, [f.label for f in above], candidate, posting):
        if field.kind != "checkbox" or field.options:
            return answer
        return Answer("true", answer.assumed) if answer.value == "Yes" else None  # a lone box: tick it or leave it
    elif re.fullmatch(r"school(?: name)?\W*", normalize_label(field.label)):
        school = _latest_school(candidate)
        return Answer(school.institution, otherwise="Other") if school and school.institution else None
    else:
        opened = [re.match(r"(company name|title)|school|degree|discipline", normalize_label(f.label)) for f in above]
        section = next(("job" if m[1] else "school" for m in reversed(opened) if m), "")
        value = section and _history(normalize_label(field.label).strip(" *"), section, candidate)
        value = value or _contact(field, candidate) or _heard(field, posting.employer)
    return Answer(value) if value else None
