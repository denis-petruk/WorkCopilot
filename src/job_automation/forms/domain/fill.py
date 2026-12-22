"""Deterministic field answers from confirmed facts, answer validation and the page route."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

import pycountry

from job_automation.candidate.domain.models import Candidate, WorkAuthorization
from job_automation.candidate.domain.work_auth import confirmed_authorizations
from job_automation.forms.domain.page import FormField, PageSnapshot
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
_PRONOUN = re.compile(r"\bpronouns?\b")  # sensitive like EEO, but the resolver owns the answer (D6)
_AUTH = re.compile(
    r"authori[sz]ed|legally|eligible to work|right to work|work permit|"
    r"(work|employment) authori[sz]ation|authori[sz]ation to work|employment eligibility"
)
_SPONSOR = re.compile(r"sponsor|visa")
_CONSENT = re.compile(r"\b(consent|agree|agreement|acknowledge|privacy|terms)\b")
# Only the user (or a saved answer of theirs) answers these: never a model, never a guess from the profile.
_ATTESTATION = re.compile(
    r"\bi (hereby |have )?(read|certify|attest|declare|affirm|acknowledge|agree|consent|accept|understand|confirm|"
    r"authori[sz]e)\b|\b(certify|certifies|attest\w*|signature|e-?sign\w*)\b"
)
# Attestations, consent and a lone checkbox are given for one posting: never written down, never used again.
_ONE_TIME = re.compile(r"\bby (checking|submitting|signing|clicking)\b")
_PERSONAL = re.compile(
    r"\b(citizen(ship)?(?! developer)|your age|age (group|range|bracket)|of age|how old|years old|religio\w*|"
    r"your faith|marital|are you married|civil status|arbitrat\w*|"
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
_SPONSOR_KIND = r"(?:(?:employer|company|immigration|employment|work|visa) )*"
_SPONSOR_FORM = re.compile(
    rf"(?:will|do|would) you(?: or will you)? (?:require|need) (?:an? )?{_SPONSOR_KIND}sponsorship"
    r"(?: for (?:an? )?(?:employment|work|employment-based)(?: visa| work permit| permit| authori[sz]ation)?"
    r"(?: status)?| for (?:an? )?(?:work )?(?:visa|permit)(?: status)?)?"
    rf"(?: to {_LAWFULLY}(?:work|be employed|continue working){_AT}| (?:in|within) <c>)?"
    r"(?: to (?:obtain|maintain|keep) (?:work authori[sz]ation|employment eligibility)(?: (?:in|within) <c>)?)?"
    r"(?: (?:for|from) (?:us|our company|this (?:role|position|job|company)))?"
)
_SPONSOR_HEADING = re.compile(rf"(?:visa )?sponsorship requirements?(?: for employment)?{_AT}")  # options state it
_WITHOUT_FORM = re.compile(
    rf"(?:are you |can you )?{_LAWFULLY}(?:(?:{_ALLOWED}|able) to )?{_LAWFULLY}work{_AT} without "
    rf"(?:the need for |needing |requiring )?(?:any )?{_SPONSOR_KIND}sponsorship{_AT}"
)
_NOW = re.compile(r"\b(?:now|currently|presently)\b")
_WHEN = (
    r"\b(?:now|currently|presently)\b,?(?: or,?(?: will you)?(?: at (?:any|some) (?:time|point))?"
    r"(?: in the future)?\b,?)?",
    r"\b(?:or )?(?:at (?:any|some) (?:time|point) )?in the future\b,?",
)
_EXAMPLES = re.compile(r"\((?:e\.g\.|for example|such as|including|yes ?/ ?no|required)[^)]*\)")
_THE_COUNTRY = re.compile(
    r"\b(?:the country (?:in which|where) (?:this|the) (?:job|role|position) is (?:located|based)|"
    r"the country of (?:this|the) (?:job|role|position)|this country)\b"
)
_CHOOSE = " — choose one: "
_PLACEHOLDER = re.compile(r"(select|choose|please (select|choose))\b|-+$")
LegalKind = Literal["authorization", "sponsorship", "without_sponsorship"]
# A person's name: only the confirmed profile answers it; a model would invent one (live "Preferred Name").
_PERSON_NAME = re.compile(
    r"\b(preferred|full|legal|first|last|middle|given|family|your|candidate'?s?|applicant'?s?) (first )?names?\b|"
    r"\bsurname\b|\bnick ?names?\b|"
    r"\bname pronunciation\b|^names?\W*$"
)
_DECLINE = re.compile(r"decline|prefer not|do not wish|don'?t wish|not to (say|answer|disclose)")
# A URL, email or @handle: the model never sees the candidate's links, so one it writes is invented (live "@example").
_CONTACT = re.compile(
    r"https?://[^\s<>\"']+|\bwww\.[^\s<>\"']+|[\w.+-]+@[\w-]+(?:\.[\w-]+)+|(?<![\w.@])@\w{1,30}\b|"
    # scheme-less, lowercase only so "Node.js", "Next.js/React", "ASP.NET" stay prose: a common TLD, or any path
    r"\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|net|org|io|dev|me|ai|co|app|ca|xyz|tech|info|site|website|page|blog|online|link|us|uk)\b(?:/[^\s<>\"']*)?|"
    r"\b[a-z][a-z0-9-]*(?:\.[a-z][a-z0-9-]*)+/[^\s<>\"']*"  # letter-led labels: "3.13/3.12" is prose
)
_YES = ("yes", "true")
MAX_ANSWER_CHARS = 2000
Route = Literal["continue", "park", "skip"]


@dataclass(frozen=True, slots=True)
class PageRoute:
    route: Route
    reasons: tuple[str, ...] = ()
    details: tuple[str, ...] = ()  # "<label>: <why>" per ERROR; page text, never sent to a model


HardPiiCategory = Literal["hard_pii"]


def hard_pii_category(label: str) -> HardPiiCategory | None:
    """hard_pii when the label names a hard identifier; never askable, never sent to a model."""
    return "hard_pii" if _HARD.search(normalize_label(label)) else None


def is_user_only(label: str) -> bool:
    """Consent, attestations, personal status and pay: the profile holds no answer, so only the user has one."""
    text = normalize_label(label)
    return any(p.search(text) for p in (_CONSENT, _ATTESTATION, _PERSONAL, _PAY))


QUESTION_CUT = 200  # a question reaches the owner, and its answer comes back, cut to this many characters


def is_one_time(label: str) -> bool:
    text = normalize_label(label)
    lone_checkbox = label.endswith(" — choose one: yes / no")  # as `open_label` writes it
    if len(label) >= QUESTION_CUT:  # text this long is terms to accept, and its ending may be cut off
        return True
    return lone_checkbox or any(p.search(text) for p in (_CONSENT, _ATTESTATION, _ONE_TIME))


def is_sensitive(label: str) -> bool:
    """Hard identifiers, legal questions, EEO, consent, personal status and pay: never answered by a model."""
    text = normalize_label(label)
    return is_user_only(label) or any(
        p.search(text) for p in (_HARD, _EEO, _PRONOUN, _AUTH, _SPONSOR, _IMMIGRATION)
    )


def legal_question(label: str) -> LegalKind | None:
    """Which confirmed fact answers this question, only when the whole question is a known form; else None."""
    head, found, _ = label.rpartition(_CHOOSE)
    text = head if found else label
    for code in country_codes(text):
        country = pycountry.countries.get(alpha_2=code)
        for name in (getattr(country, "official_name", None), country.name):
            if name:
                text = re.sub(rf"(?<!\w)(?:the )?{re.escape(name)}(?!\w)", "<c>", text, flags=re.IGNORECASE)
        for alias in sorted(_ALIASES.get(code, ()), key=len, reverse=True):  # case-sensitive: "us" is a word
            text = re.sub(rf"(?<!\w)(?:(?:the|The) )?{re.escape(alias)}(?!\w)", "<c>", text)
    text = _THE_COUNTRY.sub("<c>", _EXAMPLES.sub(" ", normalize_label(text)))
    for pattern in _WHEN:
        text = re.sub(pattern, " ", text)
    text = " ".join(text.replace(",", " ").split()).strip(" *?.:")
    if _SPONSOR_FORM.fullmatch(text) or _SPONSOR_HEADING.fullmatch(text):
        return "sponsorship"
    if _WITHOUT_FORM.fullmatch(text):
        return "without_sponsorship"
    return "authorization" if any(p.fullmatch(text) for p in _AUTHORIZED_FORMS) else None


def asks_without_sponsorship(label: str) -> bool:
    return legal_question(label) == "without_sponsorship"


def legal_value(label: str, authorized: bool, requires_sponsorship: bool | None) -> bool | None:
    """The yes or no that a confirmed entry supports for this question; None leaves it to the user."""
    kind = legal_question(label)
    if kind == "authorization":
        return authorized
    if kind == "sponsorship":
        text = normalize_label(label)
        if requires_sponsorship and _NOW.search(text) and "future" not in text:
            return None  # needed now or later is one fact, so "do you need it today" is the owner's
        return requires_sponsorship
    if kind == "without_sponsorship":  # needs both facts
        if not authorized or requires_sponsorship:
            return False
        return None if requires_sponsorship is None else True
    return None


_sensitive = is_sensitive


_ALIASES = {"US": ("US", "U.S.", "USA", "U.S.A."), "GB": ("UK", "U.K.")}  # bare codes like NO, IN, CA are words


def country_codes(label: str) -> list[str]:
    """ISO codes of every country the question names, by name or an unambiguous alias."""
    return [
        c.alpha_2
        for c in pycountry.countries
        if re.search(rf"\b{re.escape(c.name)}\b", label, re.IGNORECASE)
        or any(re.search(rf"(?<!\w){re.escape(a)}(?!\w)", label) for a in _ALIASES.get(c.alpha_2, ()))
    ]


def _authorization(candidate: Candidate, label: str) -> WorkAuthorization | None:
    """The confirmed entry whose country the question names. A question that names no country matches none."""
    named = country_codes(label)
    return next((e for e in confirmed_authorizations(candidate.application_profile) if e.country_code in named), None)


def _known(candidate: Candidate, label: str) -> str | None:
    text, info = normalize_label(label), candidate.personal_info
    if is_user_only(label):
        return None
    if _SPONSOR.search(text) or _AUTH.search(text):
        entry = _authorization(candidate, label)
        value = None if entry is None else legal_value(label, entry.authorized, entry.requires_sponsorship)
        return None if value is None else ("Yes" if value else "No")
    if re.search(r"birth|dob", text):
        return info.date_of_birth.isoformat() if info.date_of_birth else None
    if re.search(r"first name|given name|\bpreferred names?\b", text) and "pronunciation" not in text:
        return info.first_name
    if re.search(r"last name|surname|family name", text):
        return info.last_name
    if re.fullmatch(r"(full |legal )?name", text):
        return " ".join(part for part in (info.first_name, info.last_name) if part) or None
    if re.search(r"e-?mail", text):
        return info.email
    if "phone" in text or "mobile" in text:
        return info.phone_number
    if text in ("city", "current city") and info.location:
        return info.location.city
    if _NOTICE.search(text):
        return str(candidate.application_profile.notice_period_days)
    return next((link.url for link in candidate.links if link.type.strip() and link.type.casefold() in text), None)


def _choose(field: FormField, value: str) -> str | None:
    """Map a confirmed value onto the field. A choice takes the matching option, else Other for non-sensitive fields."""
    if field.kind == "checkbox":
        return "true" if value.casefold() in _YES else "false"
    if field.kind not in ("select", "radio"):
        return value
    folded = value.casefold()
    for option in field.options:
        if option.casefold() == folded or (folded in ("yes", "no") and option.casefold().startswith(folded)):
            return option
    other = next((o for o in field.options if o.casefold() == "other"), None)
    return None if _sensitive(field.label) else other


def expected(candidate: Candidate, field: FormField) -> str | None:
    """The confirmed value for this field, or None when Python cannot decide."""
    if field.group:  # a radio option: "Yes" for the question is not "check this button"
        return None
    value = _known(candidate, field.label)
    if value is None and _EEO.search(normalize_label(field.label)):
        return next((o for o in field.options if _DECLINE.search(o.casefold())), None)
    return None if value is None else _choose(field, value)


GENERAL = "any employer"  # the scope of an answer reused wherever the same question is asked
_HEARD = re.compile(r"\b(how|where) did you (first )?(hear|find|learn)\b")
_RELOCATE = re.compile(r"\brelocat")
_EXPECTED_PAY = re.compile(
    r"\b(salary|compensation|pay|wage|rate) (expectations?|requirements?)\b|"
    r"\b(expected|desired|target|current|minimum)\b[^.?]{0,30}\b(salary|compensation|pay|wage|rate)\b|"
    r"^(salary|compensation)\W*$"
)


_NOT_SHARED = re.compile(  # legal wording: one employer's answer is never given to another
    r"\b(legal\w*|laws?|lawful\w*|permit|agree\w*|consent\w*|certif\w*|acknowledg\w*|attest\w*|accept|declare|"
    r"privacy|gdpr|non.?compete|non.?solicit\w*|restrictive covenant)\b"
)


def answer_scope(company: str, label: str) -> str:
    """Who one saved answer is for: every employer for a general question, else this one only."""
    text = normalize_label(label)
    words = [w for w in re.sub(r"[^\w\s]", " ", company.casefold()).split() if w != "the" and len(w) > 2]
    if words and re.search(rf"\b{re.escape(words[0])}\b", text):
        return company
    legal = (_NOT_SHARED, _CONSENT, _ATTESTATION, _PERSONAL, _HARD, _EEO, _IMMIGRATION)
    if is_one_time(label) or is_country_question(label) or any(p.search(text) for p in legal):
        return company
    if _NOTICE.search(text) or _HEARD.search(text) or _EXPECTED_PAY.search(text):
        return GENERAL
    if _RELOCATE.search(text) and not re.search(r"\b(this|our)\b", text):
        return GENERAL
    return company


def saved_answer(lookup: Callable[[str, str], str | None], company: str, label: str) -> str | None:
    """The owner's answer for this employer, else the shared one when the question is a general one."""
    found = lookup(company, label)
    if found is None and answer_scope(company, label) == GENERAL:
        found = lookup(GENERAL, label)
    return found


def question_text(label: str) -> str:
    """The question as the form words it, without the choice list and the required mark."""
    head, found, _ = label.rpartition(_CHOOSE)
    return (head if found else label).rstrip(" *")


def choices_of(label: str) -> list[str]:
    """The choices an open question offers its owner, as `open_label` wrote them."""
    _, found, tail = label.rpartition(_CHOOSE)
    return tail.split(" / ") if found else []


def open_label(field: FormField, fields: Sequence[FormField]) -> str:
    """What an unanswered field is asked, and its answer saved, under: a radio group is one question."""
    if field.group:
        parts = [f.label.rpartition(" — ") for f in fields if f.group == field.group]
        if parts and parts[0][0] and len({question for question, _, _ in parts}) == 1:
            return f"{parts[0][0]}{_CHOOSE}{' / '.join(option for _, _, option in parts)}"
        return field.label
    if field.kind == "checkbox":
        return f"{field.label}{_CHOOSE}yes / no"
    offered = [o for o in field.options if o.strip() and not _PLACEHOLDER.match(o.strip().casefold())]
    plain = {o.strip().casefold() for o in offered} <= {"yes", "no"}
    if not plain and is_country_question(field.label) and not any(" / " in o for o in offered):
        return f"{field.label}{_CHOOSE}{' / '.join(offered)}"  # the owner picks among the form's own words
    return field.label


def stored_value(field: FormField, value: str | None) -> str | None:
    """A human answer saved earlier, used only when it fits this field's current kind and choices."""
    if field.group:  # only the button the owner named; the others are left alone
        option = field.label.rpartition(" — ")[2]
        return "true" if value is not None and option.casefold() == value.strip().casefold() else None
    if value is not None and field.kind == "checkbox":
        return "true" if value.casefold() in _YES else "false"
    return valid_answer(field, value)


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


def is_country_question(label: str) -> bool:
    text = normalize_label(label)
    return bool(_AUTH.search(text) or _SPONSOR.search(text))


def askable(field: FormField) -> bool:
    """Required, empty, non-sensitive text or choice fields may go to the model; everything else never does."""
    return (
        field.required
        and not field.value.strip()
        and field.kind in ("text", "textarea", "select")
        and not _sensitive(field.label)
        and not is_person_name(field.label)
    )


def valid_answer(field: FormField, value: str | None) -> str | None:
    """A model answer is used only if it is a permitted choice or bounded text."""
    if value is None or not value.strip():
        return None
    if field.kind in ("select", "radio"):
        return next((o for o in field.options if o.casefold() == value.strip().casefold()), None)
    return value.strip() if len(value) <= MAX_ANSWER_CHARS else None


def is_non_legal_model_target(field: FormField, profile: Candidate) -> bool:
    """True when a visible open/choice field is unresolved by profile facts and safe for model drafting."""
    if not field.visible or field.kind not in ("text", "textarea", "select"):
        return False
    if field.value.strip():
        return False
    if _sensitive(field.label) or hard_pii_category(field.label) is not None or is_person_name(field.label):
        return False
    return expected(profile, field) is None


def route_page(snapshot: PageSnapshot, wanted: dict[str, str | None], refused: dict[str, str]) -> PageRoute:
    """Skip beats park beats continue. A required field is judged on the value actually read back."""
    errors: list[str] = []
    details: list[str] = []
    missing: list[str] = []
    answered = {f.group for f in snapshot.fields if f.group and f.value == "true"}
    for field in snapshot.fields:
        if not field.required or field.group in answered:
            continue
        want = wanted.get(field.id)
        if field.error or (want is not None and field.value != want):
            errors.append(f"ERROR:{field.label}")
            why = " ".join(field.message.split())[:120]
            why = why or ("marked invalid by the page" if field.error else "value did not stay after filling")
            details.append(f"{field.label}: {why}")
        elif field.id in refused and not field.value.strip() and not is_country_question(field.label):
            errors.append(f"ERROR:{field.label}:{refused[field.id]}"[:120])
            details.append(f"{field.label}: {refused[field.id]}")
        elif want is None and (_sensitive(field.label) or not field.value.strip() or field.value == "false"):
            reason = f"MISSING:{open_label(field, snapshot.fields)}"
            if reason not in missing:
                missing.append(reason)
    if errors:
        return PageRoute("skip", tuple(errors), tuple(details))
    return PageRoute("park", tuple(missing)) if missing else PageRoute("continue")
