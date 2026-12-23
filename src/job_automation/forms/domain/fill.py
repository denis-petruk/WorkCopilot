"""What a form question asks: who may answer it, which confirmed fact does, and what is still empty."""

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
    r"\b(ssn|social security|social insurance|sin number|date of birth|birth ?date|dob|passport|national id|"
    r"driver'?s? licen[cs]e|criminal|convict\w*|credit|drug|clearance|sin|ssn|social insurance number|"
    r"government[- ]?(issued )?id|gov\.? ?id|security clearance|national insurance|ni number|itin|tin|"
    r"tax(payer)?[- ]?(id|identification|file)( number)?)\b"
)
_EEO = re.compile(
    r"\b(gender|sex|race|ethnic\w*|veteran|disabilit\w*|hispanic|sexual orientation|transgender|lgbt\w*)\b"
)
_PRONOUN = re.compile(r"\bpronouns?\b")
_AUTH = re.compile(
    r"authori[sz]ed|legally|eligible to work|right to work|work permit|"
    r"(work|employment) authori[sz]ation|authori[sz]ation to work|employment eligibility"
)
_SPONSOR = re.compile(r"sponsor|visa")
_CONSENT = re.compile(r"\b(consent|agree|agreement|acknowledge|privacy|terms)\b")
# Only the user answers these: never a model, never a guess from the profile.
_ATTESTATION = re.compile(
    r"\bi (hereby |have )?(read|certify|attest|declare|affirm|acknowledge|agree|consent|accept|understand|confirm|"
    r"authori[sz]e)\b|\b(certify|certifies|attest\w*|signature|e-?sign\w*)\b"
)
_PERSONAL = re.compile(
    r"\b(citizen(ship)?(?! developer)|your age|age (group|range|bracket)|of age|how old|years old|religio\w*|"
    r"your faith|marital|are you married|civil status|arbitrat\w*|non-?compete|"
    r"background[- ]?(check|screen\w*|investigation|verification))\b|^age\b|\bage\W*$"
)
_PAY = re.compile(
    r"\b(salary|salaries|wages?|remuneration|"
    r"(desired|expected|target|current|minimum) (total )?(compensation|pay|rate)|"
    r"(compensation|pay) (expectations?|requirements?|rate|range)|(hourly|day) rate)\b|^compensation\b"
)
_IMMIGRATION = re.compile(r"\bimmigration status\b")
_NOTICE = re.compile(
    r"\bnotice period\b|\bperiod of notice\b|\bmuch notice\b|"
    r"\bnotice\b.*\b(days?|weeks?|months?|give|need|require)|\b(days?|weeks?|months?)\b.*\bnotice\b"
)
# The only questions code answers: the whole question must be one of these forms (with <c> for the one country
# it names and the "now or in the future" wording removed). Anything else goes to the owner.
_LAWFULLY = r"(?:(?:legally|lawfully) )?"
_ALLOWED = r"(?:authori[sz]ed|eligible|entitled|permitted)"
_AT = r"(?: (?:in|within) <c>)?"
_FOR_US = r"(?: (?:for|at|with) <us>)"
_AUTHORIZED_FORMS = tuple(
    re.compile(pattern)
    for pattern in (
        rf"(?:are you )?{_LAWFULLY}{_ALLOWED} to {_LAWFULLY}(?:work|be employed)(?: legally| lawfully)?{_AT}",
        rf"are you (?:legally|lawfully) able to work{_AT}",
        rf"do you (?:have|hold|possess) (?:the |a )?(?:(?:legal|lawful) )?(?:right|authori[sz]ation|permission) to "
        rf"{_LAWFULLY}(?:work|be employed){_AT}",
        r"can you (?:legally|lawfully) work (?:in|within) <c>",
    )
)
_AT_US = re.compile(rf"(?: if hired by <us>|{_FOR_US})")  # an authorization question about this employer only
_SPONSOR_KIND = r"(?:(?:employer|company|immigration|employment|work|visa) )*"
_SPONSOR_FORM = re.compile(
    rf"(?:will|do|would) you(?: or will you)? (?:require|need) (?:an? )?{_SPONSOR_KIND}sponsorship"
    r"(?: for (?:an? )?(?:employment|work|employment-based)(?: visa| work permit| permit| authori[sz]ation)?"
    r"(?: status)?| for (?:an? )?(?:work )?(?:visa|permit)(?: status)?)?"
    rf"(?: (?:in order )?to {_LAWFULLY}(?:work|be employed|continue working){_FOR_US}?{_AT}(?: <c>)?"
    r"| (?:for|in|within) <c>| to (?:remain|stay) in <c>)?"
    r"(?: to (?:obtain|maintain|keep|retain|continue|extend)(?: or (?:continue|extend))? (?:your )?"
    r"(?:work authori[sz]ation|employment eligibility)(?: status)?(?: (?:in|within) <c>)?)?"
    r"(?: (?:for|from|at|with) (?:us|<us>|our company|this (?:role|position|job|company)))?"
)
_SPONSOR_US = re.compile(  # "will you require Example Corp to sponsor you for a work permit for Canada"
    r"(?:will|do|would) you (?:require|need) (?:<us>|us|our company|an employer) to sponsor you"
    r"(?: for (?:an? )?(?:employment |work )?(?:visa|permit|authori[sz]ation))?(?: (?:to work )?(?:for|in) <c>)?"
)
_SPONSOR_HEADING = re.compile(rf"(?:visa )?sponsorship requirements?(?: for employment)?{_AT}")  # options state it
_COMPANY = r"(?:<us>|us|(?:the|our|this) company)"
_SUPPORT_FORM = re.compile(  # examples may follow, but no second question ("you"); the owner sees the answer
    r"(?:will|do) you (?:require|need)(?: or will you (?:require|need))? (?:any )?immigration-related support or "
    rf"sponsorship(?: from {_COMPANY})?(?: (?:in order )?to (?:begin|start|continue)(?: or continue)? (?:your )?"
    rf"employment(?: (?:with|at) {_COMPANY})?)?(?:\W+this includes (?:(?!\byou\b)[^?])*)?|"
    r"(?:will|do) you (?:require|need) (?:employer sponsorship or other employer assistance to obtain extend or "
    r"maintain authori[sz]ation to work in <c>|(?:our|<us>) assistance with work authori[sz]ation|"
    r"<us> to commence \W*sponsor\W* an immigration(?: or work permit)? case in order to employ you)"
)
_WITHOUT_FORM = re.compile(
    rf"(?:are you |can you )?{_LAWFULLY}(?:(?:{_ALLOWED}|able) to )?{_LAWFULLY}work{_AT} without "
    rf"(?:the need for |needing |requiring )?(?:any )?{_SPONSOR_KIND}sponsorship{_AT}"
)
# Both mean: allowed to work, and nobody has to sponsor it. The owner sees the answer.
_UNRESTRICTED_FORM = re.compile(
    rf"are you {_LAWFULLY}{_ALLOWED} to {_LAWFULLY}work(?: legally| lawfully)?{_AT} for any employer|"
    rf"do you (?:have|hold|possess) (?:the |an )?unrestricted (?:right|authori[sz]ation|permission) to "
    rf"{_LAWFULLY}(?:work|be employed){_AT}"
)
_NOW = re.compile(r"\b(?:now|currently|presently)\b")
_WHEN = (
    r"\b(?:now|currently|presently)\b,?(?: or,?(?: will you)?(?: ever\b)?(?: at (?:any|some) (?:time|point))?"
    r"(?: in the future)?\b,?)?",
    r"\b(?:or )?(?:at (?:any|some) (?:time|point) )?in the future\b,?",
)
_EXAMPLES = re.compile(
    r"\((?:e\.g\.|i\.e\.|for example|such as|including|yes ?/ ?no|required|this information will not be used)[^)]*\)"
)
_IN_BRACKETS = re.compile(r"\((without [^)]*sponsorship)\)")
_JOB = r"(?:this|the) (?:job|role|position)(?: posting)?"
_THE_COUNTRY = re.compile(  # the posting's own country, however the form says it
    rf"\bthe (?:city/)?country(?:\(s\))? (?:(?:in which|where|that) {_JOB} is (?:located|based|posted)|"
    r"(?:in which|for which|where) you are applying(?: for a (?:job|position|role)| to work)?|"
    rf"you are applying (?:to|for)|(?:of|listed for) {_JOB}|"
    r"(?:in which |where )?the (?:job|role|position) you are applying for is (?:primarily )?(?:located|based))(?!\w)|"
    r"\bthe (?:country|countries|location)(?:\(s\)|s)? you (?:have )?selected(?: in){0,2}"
    r"(?: (?:your|the) (?:previous|prior) (?:response|answer|question))?(?!\w)|"
    rf"\bthe (?:stated )?location (?:(?:of|posted for|associated with) {_JOB})(?!\w)|\bthis (?:country|location)\b"
)
HOME_COUNTRY = re.compile(
    r"\byour (?:current )?country of residence\b|(?<=remain in )your current location\b|"
    r"\bthe country (?:in which |where )?you (?:currently )?reside\b",
    re.IGNORECASE,
)
LegalKind = Literal["authorization", "authorization_here", "sponsorship", "without_sponsorship"]
# A person's name: only the confirmed profile answers it; a model would invent one (live "Preferred Name").
_PERSON_NAME = re.compile(
    r"\b(preferred|full|legal|first|last|middle|given|family|your|candidate'?s?|applicant'?s?) (first )?names?\b|"
    r"\bsurname\b|\bnick ?names?\b|"
    r"\bname pronunciation\b|^names?\W*$"
)
# A URL, email or @handle: the model never sees the candidate's links, so one it writes is invented (live "@example").
_CONTACT = re.compile(
    r"https?://[^\s<>\"']+|\bwww\.[^\s<>\"']+|[\w.+-]+@[\w-]+(?:\.[\w-]+)+|(?<![\w.@])@\w{1,30}\b|"
    # scheme-less, lowercase only so "Node.js", "Next.js/React", "ASP.NET" stay prose: a common TLD, or any path
    r"\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|net|org|io|dev|me|ai|co|app|ca|xyz|tech|info|site|website|page|blog|online|link|us|uk)\b(?:/[^\s<>\"']*)?|"
    r"\b[a-z][a-z0-9-]*(?:\.[a-z][a-z0-9-]*)+/[^\s<>\"']*"  # letter-led labels: "3.13/3.12" is prose
)
MAX_ANSWER_CHARS = 2000
QUESTION_CUT = 200  # a "question" this long is terms to accept, not something to answer
HardPiiCategory = Literal["hard_pii"]


def hard_pii_category(label: str) -> HardPiiCategory | None:
    """hard_pii when the label names a hard identifier; never askable, never sent to a model."""
    return "hard_pii" if _HARD.search(normalize_label(label)) else None


def is_user_only(label: str) -> bool:
    """Consent, attestations, personal status and pay: the profile holds no answer, so only the user has one."""
    text = normalize_label(label)
    return any(p.search(text) for p in (_CONSENT, _ATTESTATION, _PERSONAL, _PAY))


def is_sensitive(label: str) -> bool:
    """Hard identifiers, legal questions, EEO, consent, personal status and pay: never answered by a model."""
    text = normalize_label(label)
    return is_user_only(label) or any(
        p.search(text) for p in (_HARD, _EEO, _PRONOUN, _AUTH, _SPONSOR, _IMMIGRATION)
    )


_OPT_IN = re.compile(r"\bopt(?:ing)?[- ]?(?:in|out)\b")


def is_consent_choice(field: FormField) -> bool:
    """Agreeing or not to something optional, offered as a list. The model picks and the owner checks it.

    Never a statement that something is true, a signature, a background check, or a lone box to tick.
    """
    text = normalize_label(question_text(field))
    return bool(field.options or field.group) and bool(_CONSENT.search(text) or _OPT_IN.search(text)) and not any(
        p.search(text) for p in (_ATTESTATION, _PERSONAL, _PAY, _HARD, _EEO, _AUTH, _SPONSOR, _IMMIGRATION)
    )


_EDUCATION = re.compile(
    r"\b(schools?|universit\w*|colleges?|institution|degrees?|diploma|discipline|major|(?:field|area) of study|gpa|"
    r"graduat\w*|education\w*)\b"
)


def is_education(label: str) -> bool:
    return bool(_EDUCATION.search(normalize_label(label)))


def without_employer(label: str, employer: str) -> str:
    """The question with the employer's name as "<us>": a name may hold a country ("Example Canada") or any word."""
    name = re.escape(employer.strip()) or r"(?!)"  # no name matches nothing
    text = re.sub(rf"(?<!\w){name}['’]s?(?= sponsorship)", "employer", label)
    return re.sub(rf"(?<!\w){name}(?!\w)", "<us>", text)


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
    return HOME_COUNTRY.sub("<c>", _THE_COUNTRY.sub("<c>", text))


_LIVE_THERE = re.compile(
    r"(?:are you (?:currently )?(?:located|living|residing|based)|do you (?:currently )?(?:live|reside)|"
    r"i confirm that i (?:live|reside)) in (?:or (?:willing|able|open) to relocate to )?<c>\W*"
)


def asks_if_you_live_there(label: str) -> bool:
    return bool(_LIVE_THERE.fullmatch(_with_country_marked(label)))


def legal_question(label: str) -> LegalKind | None:
    """Which confirmed fact answers this question, only when the whole question is a known form; else None."""
    text = _with_country_marked(label)
    for pattern in _WHEN:
        text = re.sub(pattern, " ", text)
    text = " ".join(text.replace(",", " ").split()).strip(" *?.:")
    if _SPONSOR_FORM.fullmatch(text) or _SPONSOR_US.fullmatch(text) or _SPONSOR_HEADING.fullmatch(text):
        return "sponsorship"
    if _SUPPORT_FORM.fullmatch(text):
        return "sponsorship"
    if _WITHOUT_FORM.fullmatch(text) or _UNRESTRICTED_FORM.fullmatch(text):
        return "without_sponsorship"
    asked = " ".join(_AT_US.sub("", text, count=1).split())
    if not any(p.fullmatch(asked) for p in _AUTHORIZED_FORMS):
        return None
    return "authorization" if asked == text else "authorization_here"


def legal_value(label: str, authorized: bool, requires_sponsorship: bool | None) -> bool | None:
    """The yes or no that a confirmed entry supports for this question; None leaves it to the user."""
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


# The model's whole scope, stated positively: a text box whose question starts like an open question about work,
# motivation or experience, in English. Anything code does not recognise belongs to the owner.
_POLITE = re.compile(
    r"^(?:(?:can|could|would|will) you |please |briefly |in (?:a few|your own) (?:words|sentences), )+"
)
_OPENER = re.compile(
    r"(?:why\b|describe\b|(?:tell|walk) (?:us|me)\b|share\b|explain\b|give (?:us |me )?an example\b|"
    r"what (?:interests|excites|draws|attracts|motivates|inspires)\b|what (?:makes|made) you\b|"
    r"what (?:is|are|was|were) your (?:\w+ )?experiences?\b|what experience\b|what (?:have|did) you\b|"
    r"how (?:have|would|did|do) you\b)"
)
_ABOUT_WORK = re.compile(
    r"\b(work\w*|role|job|position|compan\w*|team|experienc\w*|project\w*|buil[dt]\w*|skills?|interest\w*|"
    r"excit\w*|motivat\w*|join\w*|us|here|career|challeng\w*|problem\w*|technical|code|system\w*|"
    r"product\w*|achievement\w*|proud|led|lead\w*|design\w*|develop\w*|engineer\w*|learn\w*)\b"
)
_ENGLISH = re.compile(r"\b(you|your|us|our|we|this|why|the)\b")
_PERSONAL_OR_FACT = re.compile(  # a second barrier beside `is_sensitive`
    r"\b(status|citizen\w*|national\w*|visa|permits?|sponsor\w*|authori[sz]\w*|immigra\w*|residen\w*|refugee|"
    r"asylum|indigen\w*|aborigin\w*|first nations?|ancestry|ethnic\w*|disab\w*|health|medical|pregnan\w*|"
    r"accommodation\w*|age|born|birth\w*|family|relatives?|spouse|salary|compensation|pay|clearance|"
    r"convict\w*|arrest\w*|crim\w*|felony|offen[cs]e\w*|background|export control|itar|u\.?s\.? person|"
    r"green card|opt|cpt|h-?1b|legal\w*|laws?|lawful\w*|eligib\w*|consent\w*|agree\w*|certif\w*|confirm\w*|"
    r"veteran|military|gender|race|religio\w*|marital|terminat\w*|fired|dismiss\w*|non-?compete|restrict\w*|"
    r"relocat\w*|notice period|start date|available|availability|how (?:many|much|long|old)|yes or no|"
    r"select|choose|if (?:yes|so|no))\b"
)
_OWNER_TOPICS = re.compile(  # personal histories that read like work questions, grouped by topic
    r"\b(?:"
    # clearance and vetting
    r"clearances?|cleared|top secret|polygraph|vett(?:ed|ing)|"
    # dismissal and reasons for leaving
    r"let go|laid off|lay-?offs?|redundan\w*|resign\w*|quit\w*|depart(?:ed|ing|ure)\w*|part(?:ed)? ways|"
    r"leav(?:e|es|ing)|"
    r"left|mov(?:e|ed|ing) on|(?:looking|seeking)(?: for)? (?:a |an )?(?:new|another|change)|severance|disciplinary|"
    r"misconduct|suspended|performance improvement|"
    # relatives and connections at the company
    r"(?<!-)relat(?:ion\w*|ed)|anyone|someone|anybody|somebody|do you know|you know|friends?|connections?|connected to|"
    r"acquaint\w*|partners?|siblings?|parents?|refer(?:red|ral|rals|ence|ences|rer)?|who works?|employees?|staff|"
    # military service
    r"armed forces|armed services|army|navy|naval|air force|marines?|coast guard|national guard|reservists?|reserves?|"
    r"enlist\w*|conscript\w*|combat|serv(?:e|ed|ing) in|service member\w*|"
    # leave and gaps in employment
    r"maternity|paternity|parental|sabbatical|gaps?|career break|time (?:off|away)|break in|unemploy\w*|"
    r"out of (?:work|the workforce)|absences?|care-?giv\w*|carer|"
    # health
    r"health|mental|illness\w*|diseases?|injur\w*|diagnos\w*|conditions?|therap\w*|medication|sick\w*|"
    r"well-?being|neurodiver\w*|autis\w*|adhd|dyslexi\w*|chronic|impair\w*|surgery|vaccin\w*|"
    # nationality and origin
    r"nationalit\w*|origins?|countr(?:y|ies)|home ?town|where (?:are|were|did) you|"
    r"where you(?!['’]ve (?:built|used|led|solved|shipped))|"
    r"grew up|grow up|"
    r"mother tongue|first language|native|heritage|ancestr\w*|descent|foreign\w*|abroad|overseas|emigrat\w*|passport"
    r")\b"
)
_YES_NO_SENTENCE = re.compile(r"(?:[.?!:;]|\band\b|\bor\b) *(?:are|is|am|do|does|did|will|would|have|has|can|may) ")


def is_open_question(field: FormField) -> bool:
    """True only for a free text question code recognises as open: the one kind a model may draft."""
    label = field.label.replace("résumé", "resume").replace("Résumé", "Resume")
    if field.kind not in ("text", "textarea") or field.options or field.group or len(label) >= QUESTION_CUT:
        return False
    if any(c.isalpha() and not c.isascii() for c in label):
        return False
    text = normalize_label(label).strip(" *")
    return bool(
        _OPENER.match(_POLITE.sub("", text))
        and _ABOUT_WORK.search(text)
        and _ENGLISH.search(text)
        and not _PERSONAL_OR_FACT.search(text)
        and not _OWNER_TOPICS.search(text)
        and not _YES_NO_SENTENCE.search(text)
        and not is_sensitive(field.label)
        and hard_pii_category(field.label) is None
        and not is_person_name(field.label)
    )


_ALIASES = {"US": ("US", "U.S.", "USA", "U.S.A."), "GB": ("UK", "U.K.")}  # bare codes like NO, IN, CA are words


def country_codes(label: str) -> list[str]:
    """ISO codes of every country the question names, by name or an unambiguous alias."""
    return [
        c.alpha_2
        for c in pycountry.countries
        if re.search(rf"\b{re.escape(c.name)}\b", label, re.IGNORECASE)
        or any(re.search(rf"(?<!\w){re.escape(a)}(?!\w)", label) for a in _ALIASES.get(c.alpha_2, ()))
    ]


def is_legal_fact(label: str) -> bool:
    """An authorization or sponsorship question: only the confirmed answer for its country is ever used."""
    text = normalize_label(label)
    return bool(_AUTH.search(text) or _SPONSOR.search(text))


def is_notice_question(label: str) -> bool:
    return bool(_NOTICE.search(normalize_label(label)))


def is_eeo(label: str) -> bool:
    return bool(_EEO.search(normalize_label(label)))


def question_text(field: FormField) -> str:
    """The question as the form words it, without the option of a radio button and the required mark."""
    return (field.label.rpartition(" — ")[0] or field.label if field.group else field.label).rstrip(" *")


def is_person_name(label: str) -> bool:
    """A field asking for the person's name: never drafted by a model."""
    return bool(_PERSON_NAME.search(normalize_label(label)))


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


def may_draft(field: FormField) -> bool:
    """A visible, required and still empty open question: the only thing a model writes on a form."""
    return field.required and field.visible and not field.value.strip() and is_open_question(field)


WHERE_YOU_LIVE = re.compile(  # the model is not told, so it would guess a country
    r"\byour (?:current|present) location\b|"
    r"\bwhere (?:are|do) you (?:currently )?(?:based|located|live|living|reside|residing)\b"
)
_NEVER_THE_MODEL = re.compile(  # what `is_sensitive` names in other words, and contacts and links it was never shown
    # legal status and limits on working
    r"\b(itar|u\.?s\.? person|green card|opt|cpt|h-?1b|refugee|protected person|asylum|residen(?:t|cy)|permits?|"
    r"(?:im)?migra\w*|autori[sz]\w*|patrocin\w*|parrainage|(?:current|legal) status|unrestricted|without restrictions?|"
    r"any employer|able to work here|post-employment|employment agreements?|"
    r"covenants?|obligations?|conflicts? of interest|shares in|"
    r"outside (?:business|employment|activities)|government (?:official|employee)|for the government|"
    # an address it was never shown, and a check for work in the United States
    r"address line|(?:street|home|mailing|postal) address|i-9|"
    # the law and dismissal
    r"felony|arrest\w*|guilty|offen[cs]es?|police|charged with|crimes?|bankrupt\w*|fired|dismissed|terminated|"
    r"secret level|pre-employment|"
    # health and family
    r"accommodations?|medical (?:conditions?|restrictions?|needs?)|disab\w*|lift|essential functions|pregnan\w*|"
    r"children|relatives?|smoke\w*|"
    # origin, identity, age and beliefs
    r"indigen\w*|aborigin\w*|first nations?|minorit\w*|equity-deserving|demographics?|you identify (?:as|with)|"
    r"your orientation|two-spirit|at least \d+|over (?:the age of )?\d+|or older|born|your generation|"
    r"politic\w*|union|"
    # pay
    r"compensation|comp|ctc|ote|annual base|(?:posted|pay) range|"
    # statements of truth and leave to contact someone
    r"true and|accurate|truthful\w*|initials|ai\b[^?]*\b(?:this|your) application|"
    r"contact your (?:current |present |former )?(?:employer|manager|supervisor|references)|"
    # contacts and links
    r"(?:home|street|mailing) address|postal code|zip code|phone number|your e-?mail|e-?mail address|"
    r"websites?|urls?|links?|portfolio|linkedin|github|twitter)\b|\$ ?\d|\bdo you identify\W*$"
)


_CUT_LIST = 100  # a search box loads its list in parts of this size: the right option may not be among them


def _is_long_essay(field: FormField) -> bool:
    """"Tell us about ...", however long; terms to accept do not start like that."""
    text = normalize_label(field.label)
    opener = _POLITE.sub("", text)
    return field.kind == "textarea" and len(text) < 4 * QUESTION_CUT and bool(
        _OPENER.match(opener) or opener.startswith("rate your ")
    )


def may_ask(field: FormField) -> bool:
    """A required empty field the model may decide. The law, pay, consent, identity and private history never."""
    question = field.model_copy(update={"label": question_text(field)})
    if field.kind == "checkbox" and _ATTESTATION.search(normalize_label(field.label)):  # "Statement — I certify ..."
        return False
    if is_consent_choice(field) or (is_pay_expectation(question.label) and (field.kind != "checkbox" or field.group)):
        return field.required and field.visible and field.value.strip() in ("", "false")
    return (
        field.required and field.visible and field.kind != "file" and bool(question.label)
        and (bool(field.group) or field.kind != "checkbox")  # a lone box to tick is a promise
        and field.value.strip() in ("", "false")
        and (field.kind != "select" or 0 < len(field.options) < _CUT_LIST)
        and not is_sensitive(question.label) and hard_pii_category(question.label) is None
        and not is_person_name(question.label) and not _OWNER_TOPICS.search(normalize_label(question.label))
        and not _NEVER_THE_MODEL.search(normalize_label(question.label))
        and not WHERE_YOU_LIVE.search(normalize_label(question.label))
        and not any(c.isalpha() and not c.isascii() for c in question.label.replace("é", "e"))
        and (len(question.label) < QUESTION_CUT or bool(field.options or field.group) or _is_long_essay(question))
    )  # fmt: skip


def needs_thought(field: FormField) -> bool:
    """A question to write about, not a fact to pick: worth the stronger model."""
    return not is_pay_expectation(field.label) and (field.kind == "textarea" or is_open_question(field))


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
