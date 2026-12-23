"""What a form question asks: who may answer it, and what is still empty."""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from typing import Literal

import pycountry

from job_automation.candidate.domain.models import Candidate
from job_automation.forms.domain.page import FormField
from job_automation.forms.domain.pay import is_pay_expectation
from job_automation.jobs.domain.policies import normalize_label
from job_automation.shared.egress import has_placeholder

_HARD = re.compile(
    r"\b(ssn|sin|sin number|social security|social insurance(?: number)?|date of birth|birth ?date|dob|passport|"
    r"national id|national insurance|ni number|itin|tin|driver'?s? licen[cs]e|government[- ]?(issued )?id|"
    r"gov\.? ?id|tax(payer)?[- ]?(id|identification|file)( number)?|criminal|convict\w*|credit|drug|clearance)\b"
)
_EEO = re.compile(
    r"\b(gender|sex|race|ethnic\w*|veteran|disabilit\w*|hispanic|sexual orientation|transgender|lgbt\w*)\b"
)
_LEGAL = re.compile(
    r"authori[sz]ed|legally|eligible to work|right to work|work permit|(work|employment) authori[sz]ation|"
    r"authori[sz]ation to work|employment eligibility|sponsor|visa"
)
# Only the owner answers these: never a model, never a guess.
_OWNER = re.compile(
    r"\b(?:"
    # statements, signatures and consent
    r"i (?:hereby |have )?(?:read|certify|attest|declare|affirm|acknowledge|agree|consent|accept|understand|confirm|"
    r"authori[sz]e)|do you confirm|certify|certifies|attest\w*|signature|e-?sign\w*|initials|truthful\w*|true and|"
    r"accurate|consent\w*|agree\w*|acknowledge|privacy|terms|opt(?:ing)?[- ]?(?:in|out)|arbitrat\w*|"
    r"contact your (?:current |present |former )?(?:employer|manager|supervisor|references)|"
    r"ai\b[^?]*\b(?:this|your) application|"
    # pay
    r"salar(?:y|ies)|wages?|remuneration|compensation|comp|ctc|ote|annual base|(?:posted|pay) range|"
    r"(?:desired|expected|target|current|minimum) (?:total )?(?:pay|rate)|(?:hourly|day) rate|"
    # legal status and limits on working
    r"citizen(?:ship)?(?! developer)|residen(?:t|cy)|(?:im)?migra\w*|refugee|protected person|asylum|permits?|itar|"
    r"u\.?s\.? person|green card|opt|cpt|h-?1b|legal\w*|lawful\w*|eligib\w*|autori[sz]\w*|patrocin\w*|parrainage|"
    r"(?:current|legal) status|unrestricted|without restrictions?|any employer|able to work here|non-?compete|"
    r"background[- ]?(?:check|screen\w*|investigation|verification)|pre-employment|post-employment|"
    r"employment agreements?|covenants?|obligations?|i-9|clearances?|cleared|secret|polygraph|vett(?:ed|ing)|"
    # crime, dismissal and reasons for leaving
    r"crimes?|felony|arrest\w*|guilty|offen[cs]es?|police|charged with|bankrupt\w*|fired|dismissed|terminated|"
    r"let go|laid off|lay-?offs?|redundan\w*|resign\w*|quit\w*|depart(?:ed|ing|ure)\w*|part(?:ed)? ways|"
    r"leav(?:e|es|ing)|left|mov(?:e|ed|ing) on|(?:looking|seeking)(?: for)? (?:a |an )?(?:new|another|change)|"
    r"severance|disciplinary|misconduct|suspended|performance improvement|"
    # a past job at this company: a wrong "no" cannot be taken back
    r"(?:previously|formerly|ever) (?:been )?(?:employed|worked) (?:here|at|for|by)|"
    r"(?:current|former) (?:\w+ ){0,2}employee|"
    # leave, health and family
    r"maternity|paternity|parental|sabbatical|gaps?|career break|time (?:off|away)|break in|unemploy\w*|"
    r"out of (?:work|the workforce)|absences?|care-?giv\w*|carer|health|mental|medical|illness\w*|diseases?|"
    r"injur\w*|diagnos\w*|conditions?|therap\w*|medication|sick\w*|well-?being|neurodiver\w*|autis\w*|adhd|"
    r"dyslexi\w*|chronic|impair\w*|surgery|vaccin\w*|disab\w*|accommodations?|lift|essential functions|pregnan\w*|"
    r"children|smoke\w*|"
    # military service
    r"military|armed forces|armed services|army|navy|naval|air force|marines?|coast guard|national guard|"
    r"reservists?|reserves?|enlist\w*|conscript\w*|combat|serv(?:e|ed|ing) in|service member\w*|"
    # identity, origin, age, beliefs and public office
    r"indigen\w*|aborigin\w*|first nations?|minorit\w*|equity-deserving|demographics?|you identify (?:as|with)|"
    r"your orientation|two-spirit|nationalit\w*|origins?|home ?town|home country|grew up|grow up|mother tongue|"
    r"first language|native|heritage|ancestr\w*|descent|abroad|overseas|emigrat\w*|your age|"
    r"age (?:group|range|bracket)|of age|how old|years old|at least \d+|over (?:the age of )?\d+|or older|born|"
    r"your generation|religio\w*|your faith|marital|are you married|civil status|politic\w*|union|"
    r"government (?:official|employee)|for the government|shares in"
    r")\b|\$ ?\d|\bdo you identify\W*$|^age\b|\bage\W*$"
)
_PRONOUN = re.compile(r"\bpronouns?\b")
# Contacts, links and names the model was never shown, so it would invent them.
_NOT_SHOWN = re.compile(
    r"\b(?:(?:home|street|mailing|postal) address|address line|postal code|zip code|phone number|your e-?mail|"
    r"e-?mail address|websites?|urls?|links?|portfolio|linkedin|github|twitter|"
    r"(?:preferred|full|legal|first|last|middle|given|family|your|candidate'?s?|applicant'?s?) (?:first )?names?|"
    r"surname|nick ?names?|name pronunciation)\b|^names?\W*$"
)
# A URL, email or @handle: the model never sees the candidate's links, so one it writes is invented.
_CONTACT = re.compile(
    r"https?://[^\s<>\"']+|\bwww\.[^\s<>\"']+|[\w.+-]+@[\w-]+(?:\.[\w-]+)+|(?<![\w.@])@\w{1,30}\b|"
    # scheme-less, lowercase only so "Node.js", "Next.js/React", "ASP.NET" stay prose: a common TLD, or any path
    r"\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|net|org|io|dev|me|ai|co|app|ca|xyz|tech|info|site|website|page|blog|online|link|us|uk)\b(?:/[^\s<>\"']*)?|"
    r"\b[a-z][a-z0-9-]*(?:\.[a-z][a-z0-9-]*)+/[^\s<>\"']*"  # letter-led labels: "3.13/3.12" is prose
)
MAX_ANSWER_CHARS = 2000
HardPiiCategory = Literal["hard_pii"]


def hard_pii_category(label: str) -> HardPiiCategory | None:
    """hard_pii when the label names a hard identifier; never sent to a model."""
    return "hard_pii" if _HARD.search(normalize_label(label)) else None


def is_legal_fact(label: str) -> bool:
    """An authorization or sponsorship question: only the confirmed answer for its country is ever used."""
    return bool(_LEGAL.search(normalize_label(label)))


def is_eeo(label: str) -> bool:
    return bool(_EEO.search(normalize_label(label)))


def is_sensitive(label: str) -> bool:
    """Legal, EEO, consent, pay, identity and private history: never answered by a model."""
    text = normalize_label(label)
    return any(p.search(text) for p in (_HARD, _EEO, _PRONOUN, _LEGAL, _OWNER))


def may_send(label: str) -> bool:
    """Whether a model may decide the question. Only English is recognised well enough to tell."""
    text = normalize_label(label)
    if not text or any(c.isalpha() and not c.isascii() for c in text.replace("é", "e")):
        return False
    if is_pay_expectation(label):
        return True
    return not (is_sensitive(label) or hard_pii_category(label) or _NOT_SHOWN.search(text))


def without_employer(label: str, employer: str) -> str:
    """The question with the employer's name as "<us>": a name may hold a country ("Example Canada") or any word."""
    name = re.escape(employer.strip()) or r"(?!)"  # no name matches nothing
    text = re.sub(rf"(?<!\w){name}['’]s?(?= sponsorship)", "employer", label)
    return re.sub(rf"(?<!\w){name}(?!\w)", "<us>", text)


_ALIASES = {"US": ("US", "U.S.", "USA", "U.S.A."), "GB": ("UK", "U.K.")}  # bare codes like NO, IN, CA are words


def country_codes(label: str) -> list[str]:
    """ISO codes of every country the question names, by name or an unambiguous alias."""
    return [
        c.alpha_2
        for c in pycountry.countries
        if re.search(rf"\b{re.escape(c.name)}\b", label, re.IGNORECASE)
        or any(re.search(rf"(?<!\w){re.escape(a)}(?!\w)", label) for a in _ALIASES.get(c.alpha_2, ()))
    ]


_EXAMPLES = re.compile(
    r"\((?:e\.g\.|i\.e\.|for example|such as|including|yes ?/ ?no|required|this information will not be used)[^)]*\)"
)
_IN_BRACKETS = re.compile(r"\((without [^)]*sponsorship)\)")
_JOB = r"(?:this|the) (?:job|role|position)(?: posting)?"
_THE_COUNTRY = re.compile(  # the posting's own country, however the form says it
    r"\bthis (?:country|location)\b|\bthe (?:city/)?(?:stated )?(?:country|location)(?:\(s\))?"
    rf"(?: (?:(?:in which|where|that) )?{_JOB} is (?:located|based|posted)|"
    r"(?: (?:in which|for which|where))? you are applying(?: for a (?:job|position|role)| to work| to| for)?|"
    r" (?:in which |where )?the (?:job|role|position) you are applying for is (?:primarily )?(?:located|based)|"
    rf" (?:of|listed for|posted for|associated with) {_JOB})(?!\w)"
)


def _with_country_marked(label: str) -> str:
    """The question in plain lower case, with every way of naming a country as "<c>"."""
    text = label
    for code in country_codes(text):
        country = pycountry.countries.get(alpha_2=code)
        for name in (getattr(country, "official_name", None), country.name):
            if name:
                text = re.sub(rf"(?<!\w)(?:the )?{re.escape(name)}(?!\w)", "<c>", text, flags=re.IGNORECASE)
        for alias in sorted(_ALIASES.get(code, ()), key=len, reverse=True):  # case-sensitive: "us" is a word
            text = re.sub(rf"(?<!\w)(?:(?:the|The) )?{re.escape(alias)}(?!\w)", "<c>", text)
    text = _EXAMPLES.sub(" ", _IN_BRACKETS.sub(r"\1", normalize_label(text)))
    return _THE_COUNTRY.sub("<c>", text)


# The only legal questions code answers: the whole question must be one of these forms. The rest is the owner's.
_LAW = r"(?:(?:legally|lawfully) )?"
_ALLOWED = r"(?:authori[sz]ed|eligible|entitled|permitted)"
_AT = r"(?: (?:in|within) <c>)?"
_KIND = r"(?:(?:employer|company|immigration|employment|work|visa) )*"
_AUTHORIZED_FORM = re.compile(
    rf"(?:are you )?{_LAW}{_ALLOWED} to {_LAW}(?:work|be employed)(?: legally| lawfully)?{_AT}|"
    rf"are you (?:legally|lawfully) able to work{_AT}|"
    rf"do you (?:have|hold|possess) (?:the |a )?(?:(?:legal|lawful) )?(?:right|authori[sz]ation|permission) to "
    rf"{_LAW}(?:work|be employed){_AT}|can you (?:legally|lawfully) work (?:in|within) <c>"
)
_AT_US = re.compile(r" (?:if hired by <us>|(?:for|at|with) <us>)")  # asks about this employer only
_TAIL = (
    r"(?: (?:(?:for|in|within|at|with|from|to (?:remain|stay) in) "
    r"(?:<c>|us|<us>|our company|(?:the|this) (?:company|role|position|job))|<c>|"
    r"for (?:an? )?(?:(?:employment-based|employment|work) ?)?(?:visa|work permit|permit|authori[sz]ation)?"
    r"(?: ?status)?|"
    r"(?:in order )?to (?:(?:legally|lawfully) )?(?:work|be employed|continue working)|"
    r"to (?:obtain|maintain|keep|retain|continue|extend)(?: or (?:continue|extend))? (?:your )?"
    r"(?:work authori[sz]ation|employment eligibility)(?: status)?))*"
)
_SPONSOR_FORM = re.compile(
    rf"(?:(?:will|do|would) you(?: or will you)? (?:require|need) (?:(?:an? )?{_KIND}sponsorship|"
    rf"(?:<us>|us|our company|an employer) to sponsor you)|sponsorship requirement for employment){_TAIL}"
)
# Both mean: allowed to work, and nobody has to sponsor it.
_WITHOUT_FORM = re.compile(
    rf"(?:are you |can you )?{_LAW}(?:(?:{_ALLOWED}|able) to )?{_LAW}work{_AT} without "
    rf"(?:the need for |needing |requiring )?(?:any )?{_KIND}sponsorship{_AT}|"
    rf"are you {_LAW}{_ALLOWED} to {_LAW}work(?: legally| lawfully)?{_AT} for any employer|"
    rf"do you (?:have|hold|possess) (?:the |an )?unrestricted (?:right|authori[sz]ation|permission) to "
    rf"{_LAW}(?:work|be employed){_AT}"
)
_NOW = re.compile(r"\b(?:now|currently|presently)\b")
_WHEN = (
    r"\b(?:now|currently|presently)\b,?(?: or,?(?: will you)?(?: ever\b)?(?: at (?:any|some) (?:time|point))?"
    r"(?: in the future)?\b,?)?",
    r"\b(?:or )?(?:at (?:any|some) (?:time|point) )?in the future\b,?",
)
LegalKind = Literal["authorization", "authorization_here", "sponsorship", "without_sponsorship"]


def legal_question(label: str) -> LegalKind | None:
    """Which confirmed fact answers this question, only when the whole question is a known form; else None."""
    text = _with_country_marked(label)
    for pattern in _WHEN:
        text = re.sub(pattern, " ", text)
    text = " ".join(text.replace(",", " ").split()).strip(" *?.:")
    if _SPONSOR_FORM.fullmatch(text):
        return "sponsorship"
    if _WITHOUT_FORM.fullmatch(text):
        return "without_sponsorship"
    asked = " ".join(_AT_US.sub("", text, count=1).split())
    if not _AUTHORIZED_FORM.fullmatch(asked):
        return None
    return "authorization" if asked == text else "authorization_here"


def legal_value(label: str, authorized: bool, requires_sponsorship: bool | None) -> bool | None:
    """The yes or no that a confirmed entry supports for this question; None leaves it to the owner."""
    kind = legal_question(label)
    if kind == "authorization":
        return authorized
    if kind == "authorization_here":  # someone who needs a sponsor may be tied to another employer
        return authorized if requires_sponsorship is False or not authorized else None
    if kind == "sponsorship":
        text = normalize_label(label)
        if requires_sponsorship and _NOW.search(text) and not re.search(r"future|\bever\b", text):
            return None  # needed now or later is one fact, so "do you need it today" is the owner's
        return requires_sponsorship
    if kind == "without_sponsorship":  # needs both facts
        if not authorized or requires_sponsorship:
            return False
        return None if requires_sponsorship is None else True
    return None


def question_text(field: FormField) -> str:
    """The question as the form words it, without the option of a radio button and the required mark."""
    return (field.label.rpartition(" — ")[0] or field.label if field.group else field.label).rstrip(" *")


def may_ask(field: FormField) -> bool:
    """A required empty field the model may decide. A lone box to tick is a promise, so it is the owner's."""
    if not (field.required and field.visible and field.value.strip() in ("", "false")) or field.kind == "file":
        return False
    if field.kind == "checkbox" and (not field.group or not may_send(field.label)):  # "Statement — I certify"
        return False
    return (field.kind != "select" or bool(field.options)) and may_send(question_text(field))


def _bare(url: str) -> str:
    return re.sub(r"^(https?://)?(www\.)?", "", url.casefold()).rstrip("/.,;:)")


def invented_contact(value: str, candidate: Candidate) -> bool:
    """True when text names a URL, email or @handle that is not the candidate's own, or carries a placeholder."""
    if has_placeholder(value):
        return True
    own = {_bare(link.url) for link in candidate.links}
    if candidate.personal_info.email:
        own.add(candidate.personal_info.email.casefold())
    handles = {"@" + url.rsplit("/", 1)[-1] for url in own if "/" in url}
    for token in _CONTACT.findall(value):
        folded = token.casefold() if token.startswith("@") else _bare(token)
        if folded not in own and folded not in handles:
            return True
    return False


def text_refused(text: str, candidate: Candidate) -> bool:
    """Drafted text that may not be typed: empty, too long, or naming a contact the candidate does not have."""
    return not text or len(text) > MAX_ANSWER_CHARS or invented_contact(text, candidate)


def still_empty(
    fields: Sequence[FormField], wanted: Mapping[str, str | None], left: Collection[str] = ()
) -> tuple[str, ...]:
    """The required questions the owner completes in the browser, judged on what the page holds now.

    ``wanted`` is what code or the writer put in each field; ``left`` the fields that refused it. A protected
    question the page came with an answer to is listed too: that answer is the site's, not the owner's.
    """
    ticked = {
        f.group for f in fields
        if f.group and f.value == "true" and (wanted.get(f.id) == "true" or not is_sensitive(f.label))
    }  # fmt: skip
    names: dict[str, None] = {}  # an insertion-ordered set
    for field in fields:
        if not field.required or field.group in ticked or not question_text(field):  # nameless: a list's own
            continue
        want = wanted.get(field.id)
        empty = not field.value.strip() or field.value == "false"
        unanswered = want is None and field.kind != "file" and is_sensitive(field.label)
        changed = want is not None and field.value != want
        if empty or unanswered or changed or field.error or field.id in left:
            names[question_text(field)] = None
    return tuple(names)
