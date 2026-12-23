"""Answers code gives from the confirmed profile. Pure: no I/O, no model calls.

Legal questions fail closed: no known question form, no single asked country, no confirmed entry for it or no one
option that says it means no answer. Neither yes nor no is ever a default there. "No" is the default only for ties
the résumé would name (``answers_no_by_default``), and the owner sees each one before Submit.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Literal

import pycountry

from job_automation.candidate.domain.models import Candidate, Location, PersonalInfo, WorkAuthorization
from job_automation.candidate.domain.work_auth import confirmed_authorizations
from job_automation.forms.domain.fill import (
    HOME_COUNTRY,
    WHERE_YOU_LIVE,
    asks_if_you_live_there,
    country_codes,
    is_eeo,
    is_legal_fact,
    is_notice_question,
    is_sensitive,
    is_user_only,
    legal_question,
    legal_value,
    without_employer,
)
from job_automation.forms.domain.page import FormField
from job_automation.forms.domain.pay import asks_if_in_range, is_pay_expectation
from job_automation.jobs.domain.policies import normalize_label

Polarity = Literal["affirmative", "negative", "decline"]
PRONOUNS_DECLINED = "decline"  # stored in ApplicationProfile.pronouns when the user declined to share

_DECLINE = re.compile(r"prefer not|decline|do not wish|don'?t wish|rather not|not to (say|answer|disclose)")
_NEGATIVE = re.compile(
    r"^(no|not|never)\b|\b(i|we) (will|do|am|have|would|did) not\b|"
    r"\b(i|we) (haven'?t|hadn'?t|don'?t|won'?t|am not|never)\b|\bnever\b|\bhave not\b"
)
_AFFIRMATIVE = re.compile(r"^yes\b|^(i|we) (will|do|have|am|would|did|require)\b|\brequire\b")
_LEGAL_SUFFIX = {"inc", "llc", "ltd", "corp", "gmbh"}
# "Company website" or an alumni board would not be true
_JOB_BOARD = re.compile(
    r"^(?!.*\b(?:school|alumni|campus|linkedin)\b).*(?:\bjob ?(?:board|site)|\bonline (?:job|search))"
)


@dataclass(frozen=True, slots=True)
class PostingContext:
    employer: str
    country: str | None  # ISO code of the one country the posting is for
    source: str
    place: str = ""  # where the board says the job is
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


def _iso(value: str | None) -> str | None:
    try:
        return str(pycountry.countries.lookup((value or "").strip()).alpha_2)
    except LookupError:
        return None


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
    if HOME_COUNTRY.search(field.label):
        country = _iso((candidate.personal_info.location or Location()).country)
    elif country is None and not country_codes(field.label) and _SELECTED.search(normalize_label(field.label)):
        country = _work_country(candidate, posting)  # what code picked in the question before
    facts = confirmed_authorizations(candidate.application_profile)
    entry = next((e for e in facts if e.country_code == country), None)
    answer = None if entry is None else legal_value(field.label, entry.authorized, entry.requires_sponsorship)
    if answer is None:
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
    asks_sponsorship = legal_question(field.label) == "sponsorship"
    return _true_option(option, asks_sponsorship, entry) if option and entry else None


_ANY_EMPLOYER = re.compile(
    r"i am authori[sz]ed to work for any employer in the country in which this (?:position|role|job) is "
    r"(?:based|located)"
)


def _work_status(field: FormField, candidate: Candidate, posting: PostingContext) -> str | None:
    """A list headed "Work Authorization": the option that says what the owner's two answers say."""
    facts = confirmed_authorizations(candidate.application_profile)
    entry = next((e for e in facts if e.country_code == posting.country), None)
    if entry is None or not entry.authorized or entry.requires_sponsorship is not False:
        return None
    return next((o for o in field.options if _ANY_EMPLOYER.fullmatch(normalize_label(o).strip(" ."))), None)


_WHERE_TO_WORK = re.compile(r"(?:from )?where do you (?:intend|plan|expect) to work(?: from)?\b")


def _near_already(field: FormField, home: Location) -> str | None:
    """"I already live near <home city>", on a list about moving."""
    if not home.city or not re.search(r"\brelocat", normalize_label(field.label)):
        return None
    already = re.compile(rf"\bi (?:already|currently) (?:live|reside)\b.*\b{re.escape(home.city.casefold())}\b")
    return next((o for o in field.options if already.search(normalize_label(o))), None)


def _work_country(candidate: Candidate, posting: PostingContext) -> str | None:
    return posting.country or _iso((candidate.personal_info.location or Location()).country)


def _country(field: FormField, value: str | None) -> str | None:
    """A stored country ("CA" or "Canada") in the words of a 250-entry list."""
    country = pycountry.countries.get(alpha_2=_iso(value) or "")
    if country is None or not field.options:
        return _fit(field, value)
    names = (getattr(country, key, None) for key in ("name", "common_name", "official_name"))
    return next((found for name in names if name and (found := match_option(name, field.options))), None)


def _learn_source(field: FormField, posting: PostingContext) -> str | None:
    if not field.options:
        return _fit(field, posting.source)
    boards = (o for o in field.options if _JOB_BOARD.search(o.casefold()))
    return match_option(posting.source, field.options) or next(boards, None) or match_option("other", field.options)


def _pronouns(field: FormField, value: str | None) -> str | None:
    """The one option that starts with them: "he/him" is "He / Him" and "He/him/his"."""
    if value in (None, PRONOUNS_DECLINED):  # nobody is asked and nothing is guessed from a name
        return _pick(field.options, "decline")
    if not value or not field.options:
        return _fit(field, value)
    said = re.findall(r"\w+", value.casefold())
    hits = [o for o in field.options if said and re.findall(r"\w+", o.casefold())[: len(said)] == said]
    return hits[0] if len(hits) == 1 else None


def _employer_key(name: str) -> str:
    tokens = re.sub(r"[^\w\s]", " ", name.casefold()).split()
    while tokens and tokens[-1] in _LEGAL_SUFFIX:
        tokens.pop()
    return " ".join(tokens)


_SCHOOL = re.compile(
    r"(?:name of )?(?:your )?(?:most recent )?(?:school|university|college|institution|college/university)"
    r"(?: name| attended)?"
)
_DEGREE = re.compile(
    r"(?:your )?(?:highest )?(?:degree|level of education|education level)"
    r"(?: type| level| obtained| earned| completed)?"
)
_FIELD_OF_STUDY = re.compile(r"(?:your )?(?:discipline|major|field of study|area of study)")
_LEVELS = (  # how a résumé names a degree, how a list offers it
    (r"\bmba\b|business administration \(m", r"business administration|\bmba\b"),
    (r"\bmaster|\bm\.?sc?\b|\bm\.?eng\b", r"^master'?s"),
    (r"\bbachelor|\bb\.?sc?\b|\bb\.?a\b|\bb\.?eng\b", r"^bachelor"),
    (r"\bph\.?d|\bdoctor of philosophy", r"philosophy|\bph\.?d"), (r"\bassociate", r"^associate"),
    (r"\bhigh school|\bsecondary", r"^(?:high|secondary) school"),
)


def is_school(label: str) -> bool:
    return bool(_SCHOOL.fullmatch(normalize_label(label).strip(" *?:")))


def _studied(field: FormField, candidate: Candidate) -> str | None:
    """School, degree and field of study from the latest education; "Other" when the list has no such thing.

    A search box shows only part of its schools, so the name itself is what gets typed there.
    """
    text = normalize_label(field.label).strip(" *?:")
    if not candidate.education:
        return None
    latest = max(candidate.education, key=lambda e: e.end_date or e.start_date or "")
    if _SCHOOL.fullmatch(text):
        return latest.institution
    degree = bool(_DEGREE.fullmatch(text))
    if not degree and not _FIELD_OF_STUDY.fullmatch(text):
        return None
    held = (latest.credential or latest.program or "") if degree else (latest.program or "")
    if not field.options:
        return _fit(field, held)
    if degree:
        for named, offered in _LEVELS:
            if re.search(named, held.casefold()):
                hits = [o for o in field.options if re.search(offered, o.casefold())]
                return hits[0] if len(hits) == 1 else None
    return match_option(held, field.options) or match_option("other", field.options)


_JOB_NOW = re.compile(
    r"(?:(?:who|what) is )?(?:your |name of )*(?P<when>current|present|most recent|latest|last)"
    r"(?P<or> ?(?:or|/) ?(?:previous|most recent|last|former|latest))? "
    r"(?:(?P<company>company|employer|organi[sz]ation)|(?:job |role |position )?(?:title|role|position))(?: name)?"
)


def _job_now(text: str, candidate: Candidate) -> str | None:
    """The current company or title; the latest one only when the question allows a previous job."""
    asked = _JOB_NOW.fullmatch(text.strip(" *?:"))
    held = [(e.company, p) for e in candidate.employment for p in e.positions]
    now = [(company, p) for company, p in held if p.is_current]
    if asked is None or not held:
        return None
    if not now and asked["when"] in ("current", "present") and not asked["or"]:
        return None
    company, position = (now or sorted(held, key=lambda h: h[1].end_date or "", reverse=True))[0]
    return company if asked["company"] else position.title


_WORK_COUNTRY = re.compile(
    r"\bcountr(?:y|ies)\b.*\b(?:anticipate|plan|intend|expect|want|would like|will be)\w* (?:on )?(?:to )?(?:be )?work"
)
_SELECTED = re.compile(r"\b(?:country|countries|location)(?:\(s\)|s)? you (?:have )?selected\b")
_ABOUT_APPLICANT = re.compile(
    r"^(?:(?:have|did) you (?:(?:ever|previously|formerly) )*(?:been )?(?:(?:previously|formerly) )?"
    r"(?:employed|worked)|are you (?:an? )?(?:(?:current|former) (?:or (?:current|former) )?)|"
    r"were you (?:(?:ever|previously|formerly) )?(?:employed|worked)|(?:previously|formerly) (?:employed|worked))\b"
)
_OTHER_PEOPLE = re.compile(r"\b(family|relative\w*|spouse|partner|friend\w*|anyone|someone|related|member|know)\b")


def _previous_employment(field: FormField, candidate: Candidate, posting: PostingContext) -> str | None:
    """"Have you worked here?" and nothing else: not a relative's job, not experience with a tool."""
    text, words = normalize_label(field.label), _employer_key(posting.employer).split()
    here = "|".join(["here", "us", "our company", "this company", *(re.escape(word) for word in words[:1])])
    if not _ABOUT_APPLICANT.search(text) or _OTHER_PEOPLE.search(text) or not re.search(rf"\b(?:{here})\b", text):
        return None
    return _pick(field.options, "affirmative" if _worked_here(candidate, posting) else "negative")


_AT_A_COMPANY = re.compile(r"\b(?:(?:worked|employed) (?:at|by)|(?:current|former) employee of) [A-Z]")


def _worked_at_another(field: FormField, candidate: Candidate) -> str | None:
    """A question about a parent company: "No" when the résumé names no company in it."""
    text = normalize_label(field.label)
    if not _AT_A_COMPANY.search(field.label) or _OTHER_PEOPLE.search(text):
        return None
    held = (_employer_key(e.company).split()[:1] for e in candidate.employment)
    return None if any(re.search(rf"\b{re.escape(w)}\b", text) for ws in held for w in ws) else _pick(
        field.options, "negative"
    )


def _worked_here(candidate: Candidate, posting: PostingContext) -> bool:
    return _employer_key(posting.employer) in {_employer_key(e.company) for e in candidate.employment}


_TIES = re.compile(
    r"\b(?:familial|family (?:members?|relationships?)|relatives?|outside business activit\w*|conflicts? of interest|"
    r"government (?:officials?|entit(?:y|ies))|politically exposed|secondary employment)\b"
)
_NO_MEANS_SOMETHING_ELSE = re.compile(r"\b(?:no|not|none|without|free (?:of|from)|confirm|willing|disclosed?)\b")


def _ties(field: FormField) -> str | None:
    """Relatives at the company, outside business, public office: always "No", the owner's own rule."""
    if _NO_MEANS_SOMETHING_ELSE.search(normalize_label(field.label)):
        return None
    return _pick(field.options, "negative")


_NEWS = re.compile(r"\b(?:talent (?:community|network|pool)|newsletters?|job alerts)\b")
_AT_THE_OFFICE = re.compile(
    r"\b(?:can|able|willing|comfortable|open|ok(?:ay)?|will|do|are) (?:you )?.*"
    r"(?:\bcommut\w*|\bon-?site\b|\bhybrid\b|\bin[- ](?:the |an |our )?office\b|\bfrom (?:the|an|our) office\b)"
)
_NOT_ONLY_THAT = re.compile(r"\b(?:relocat\w*|not|unable|prefer\w*|accommodation\w*|if)\b")


def _wants_this_job(field: FormField, home: Location, posting: PostingContext) -> str | None:
    """Yes to news from the company, and to its office when that is in the owner's own city."""
    text = normalize_label(field.label)
    if _NEWS.search(text):
        return _pick(field.options, "affirmative")
    if not home.city or not re.search(rf"\b{re.escape(home.city)}\b", posting.place, re.IGNORECASE):
        return None
    if _NOT_ONLY_THAT.search(text):
        return None
    places = re.findall(r"\b(?:in|to|at|near|our|the) ([A-Z][a-z]+)", without_employer(field.label, posting.employer))
    if not _AT_THE_OFFICE.search(text) or any(place not in home.city for place in places):
        return None  # another city is named
    return _pick(field.options, "affirmative")


# "I have read your privacy policy": agreed to on the owner's instruction, and shown to them before Submit.
_POLICY = re.compile(r"\b(?:willingness to be contacted|privacy|personal (?:data|information)|"
    r"polic(?:y|ies)|guidelines)\b")
_READ_OR_AGREED = re.compile(
    r"\b(?:i (?:have |hereby )?(?:read|acknowledge|agree|understand|consent|accept)|review and acknowledge|"
    r"by submitting)\b|\backnowledge ?/ ?confirm\b"
)
# These bind the owner or vouch for facts, so they stay the owner's.
_BINDING = re.compile(
    r"arbitrat|certif|attest|\btrue\b|truthful|accurate|background|signature|\bsign\b|"
    r"authori[sz]|compete|investigat|waive"
)
_AGREED = re.compile(
    r"^(?:yes|i (?:have|agree|acknowledge|accept|consent|understand)|acknowledge|agree|accept|confirm)\b"
)


def _policy_read(field: FormField) -> bool:
    text = normalize_label(field.label)
    said = " ".join((text, *map(normalize_label, field.options)))
    return bool(
        field.required and field.options and _POLICY.search(text) and _READ_OR_AGREED.search(said)
        and not _BINDING.search(said)
    )


def _agreed(field: FormField) -> str | None:
    hits = [o for o in field.options if _AGREED.search(normalize_label(o))]
    return hits[0] if len(hits) == 1 else None


def _pay(field: FormField, posting: PostingContext) -> str | None:
    """The posted range is fine, and what is wanted is its top. Without a range the model estimates."""
    if asks_if_in_range(field.label):
        if field.options:
            return _pick(field.options, "affirmative")
        return f"Yes, up to {posting.pay}" if posting.pay else "Yes"
    return None if field.options else posting.pay or None


# Wordings that say a little more than "allowed to work" and "needs no sponsorship", the two answers they rest on.
_WIDER_THAN_ASKED = re.compile(
    r"unrestricted|any employer|immigration-related|assistance|immigration (?:or work permit )?case|"
    r"to remain in your current location|^work authorization\W*$"
)


def shown_to_owner(label: str) -> bool:
    """Code answers more than the owner said in so many words, so the owner is shown the answer."""
    text = normalize_label(label)
    return bool(_TIES.search(text) or _WORKED_HERE.search(text) or _NEWS.search(text) or _AT_THE_OFFICE.search(text)
                or is_pay_expectation(label)
                or _WIDER_THAN_ASKED.search(text)
                or (_POLICY.search(text) and not _BINDING.search(text)))


_NOT_AN_ADDRESS = re.compile(
    r"prefer|relocat|willing|\brights?\b|authori[sz]|eligib|^(?:are|do|does|will|would|can|is|have) "
)
_NOT_WHERE_YOU_LIVE = re.compile(
    r"\b(home|origin\w*|born|birth|citizen\w*|national\w*|passport|grew|leav\w*|mov\w*|why)\b"
)
_PREFERRED_NAME = re.compile(r"preferred (first )?name|nickname|name you (go|like)")
_WORKED_HERE = re.compile(
    r"previously,? (been )?(employed|worked)|former(ly)? (employee|employed)|current or former (\S+ )?employee\b|"
    r"(ever )?(been )?employed (by|at|with)|worked (for|at|with) .{0,40}before|ever worked (for|at)\b"
)
_HEARD = re.compile(  # about the job or the company, not "tell us what you learned about graphics"
    r"\b(?:how|where) (?:did|have) you (?:\w+ ){0,2}(?:hear|heard|learn|learned|find|found)\b (?:out )?(?:about |of )?"
    r"(?:<us>|us|this|our|the (?:job|role|position|opening|opportunity|company))(?!\w)"
)
_REGION = re.compile(  # "please state your ..." is the verb, not the address field
    r"\b(province|region)\b|(?<!please )\bstate\b(?! (your|why|the|any|whether|if|how|what|when)\b)"
)


def _detail(text: str, info: PersonalInfo) -> str | None:
    """The personal detail these words ask for."""
    home = info.location or Location()
    if re.search(r"\b(?:postal|zip)\b.{0,10}\bcode\b", text):
        return home.postal_code
    if re.fullmatch(r"street address|address line [12]", text):
        return home.unit if text.endswith("2") else home.street
    if re.search(r"birth|dob", text):
        return info.date_of_birth.isoformat() if info.date_of_birth else None
    if _PREFERRED_NAME.search(text) or re.search(r"first name|given name", text):
        return None if "pronunciation" in text else info.first_name
    if re.search(r"last name|surname|family name", text):
        return info.last_name
    if re.fullmatch(r"(full |legal )?name", text):
        return " ".join(part for part in (info.first_name, info.last_name) if part) or None
    if re.search(r"e-?mail", text):
        return info.email
    return info.phone_number if re.search(r"phone|mobile", text) else None


_BUT_NOT = re.compile(r"\b(?:outside|excluding|except|other than|not)\b", re.IGNORECASE)


def _home_country_option(field: FormField, home: Location) -> str | None:
    """"Canada (outside of Quebec)" for someone in Ontario: the home country, unless the option shuts them out."""
    country, region = _iso(home.country), (home.region or "").strip()
    if country is None:
        return None
    code = f"{country}-{region.upper()}"  # "ON" is Ontario
    own = {region.casefold(), *(str(s.name).casefold() for s in pycountry.subdivisions if s.code == code)}
    hits = []
    for option in field.options:
        head, *rest = _BUT_NOT.split(option, maxsplit=1)
        if _iso(head.strip(" (,-")) == country:
            if rest and (not region or any(re.search(rf"\b{re.escape(o)}\b", rest[0].casefold()) for o in own)):
                return None
            hits.append(option)
    return hits[0] if len(hits) == 1 else None


def _place(field: FormField, text: str, home: Location) -> str | None:
    """Where the candidate lives; a preference or a right that only mentions a place is not that."""
    if re.search(r"\bcountry\b", text):
        return None if _NOT_WHERE_YOU_LIVE.search(text) else _country(field, home.country)
    if _REGION.search(text):
        return _fit(field, home.region)
    if _NOT_AN_ADDRESS.search(text) or not (
        re.search(r"\b(location|city)\b", text) or WHERE_YOU_LIVE.search(text)
    ):
        return None
    if not re.search(r"\blocation\b", text) and not WHERE_YOU_LIVE.search(text):
        return _fit(field, home.city)
    where = ", ".join(part for part in (home.city, home.region, home.country) if part)
    return _fit(field, where) or _home_country_option(field, home)


def confirmed_answer(field: FormField, candidate: Candidate, posting: PostingContext) -> str | None:
    """What the confirmed profile puts in this field, or None when only the owner can answer it."""
    text, profile = normalize_label(field.label).strip(" *"), candidate.application_profile
    if is_pay_expectation(field.label):
        return _pay(field, posting) if field.kind in ("text", "textarea", "select") else None
    home = candidate.personal_info.location or Location()
    if not is_sensitive(field.label) and (value := _wants_this_job(field, home, posting)):
        return value
    if _policy_read(field):
        return _agreed(field)
    if value := _near_already(field, home):
        return value
    if text == "work authorization" and field.options:
        return _work_status(field, candidate, posting)
    if _WHERE_TO_WORK.match(text) and not field.options and home.city:
        return _fit(field, ", ".join(filter(None, (home.city, home.region, home.country))))
    if asks_if_you_live_there(field.label) and (country := asked_country(field.label, posting.country)):
        return _pick(field.options, "affirmative") if country == _iso(home.country) else None
    if is_user_only(field.label) and legal_question(field.label) is None:  # "(e.g. you are a citizen)" is an example
        return None
    if is_legal_fact(field.label):
        return _legal(field, candidate, posting)
    if is_eeo(field.label):
        return next((o for o in field.options if option_polarity(o) == "decline"), None)
    if _WORKED_HERE.search(text):
        # "Have you or a relative worked here?": "No" would be false when the résumé names the company
        also_ties = _TIES.search(text) and not _worked_here(candidate, posting)
        return (
            _previous_employment(field, candidate, posting) or (_ties(field) if also_ties else None)
            or _worked_at_another(field, candidate)
        )  # fmt: skip
    if _TIES.search(text):
        return _ties(field)
    if _HEARD.search(normalize_label(without_employer(field.label, posting.employer))):
        # a person's name is the owner's to give
        return None if re.search(r"\bwho\b", text) else _learn_source(field, posting)
    if value := _studied(field, candidate) or _fit(field, _job_now(text, candidate)):
        return value
    if _WORK_COUNTRY.search(text):
        return _country(field, _work_country(candidate, posting))
    if value := _fit(field, _detail(text, candidate.personal_info)):
        return value
    if is_notice_question(field.label):
        return _fit(field, str(profile.notice_period_days))
    kinds = ((link.type.strip().casefold(), link.url) for link in candidate.links)
    if link := next((url for kind, url in kinds if kind and kind in text), None):
        return _fit(field, link)
    if re.search(r"\bpronouns?\b", text):
        return _pronouns(field, profile.pronouns)
    return _place(field, text, home)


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
