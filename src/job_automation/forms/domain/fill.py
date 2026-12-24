"""What a form question asks: who may answer it, and what is still empty."""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence

import pycountry

from job_automation.candidate.domain.models import Candidate
from job_automation.forms.domain.page import FormField
from job_automation.jobs.domain.policies import normalize_label
from job_automation.shared.egress import has_placeholder

_HARD = re.compile(  # identifiers and vetting: never answered and never sent to a model
    r"\b(ssn|sin|sin number|social security|social insurance(?: number)?|date of birth|birth ?date|dob|passport|"
    r"national id|national insurance|ni number|itin|tin|driver'?s? licen[cs]e|government[- ]?(issued )?id|"
    r"gov\.? ?id|tax(payer)?[- ]?(id|identification|file)( number)?|criminal|convict\w*|credit|drug|clearances?|"
    r"cleared)\b"
)
_EEO = re.compile(  # declined, never answered; a question may hide the topic that its options name
    r"\b(gender|sex|race|ethnic\w*|veteran|disabilit\w*|hispanic|sexual orientation|transgender|(?:2s)?lgbt\w*|"
    r"(?:person|people) of colou?r|pronouns?)\b|\bdo you identify\W*$"
)
_EEO_OPTION = re.compile(
    r"\b(hispanic|latin[oax]|caucasian|african[- ]american|(?:south|east) asian|pacific islander|heterosexual|bisexual|"
    r"non-?binary|cisgender|protected veteran|disabilit\w*)\b"
)
_LEGAL = re.compile(
    r"authori[sz]ed to|legally|lawfully|(?:right|eligible|eligibility|entitled|able|free) to (?:legally |lawfully )?"
    r"work|work rights|work permit|(?:work|employment) (?:authori[sz]ation|eligibility)|authori[sz]ation to work|"
    r"sponsor|visa|immigration|without (?:any )?restriction"
)
# Statements the owner is bound by. A model may agree to them; they come first in the list to check.
_BINDS = re.compile(
    r"\b(?:certify|certifies|attest\w*|declare|i affirm|acknowledge\w*|agree\w*|consent\w*|arbitrat\w*|signature|"
    r"e-?sign\w*|i (?:hereby |have )?(?:read|accept|understand|confirm|authori[sz]e)|do you confirm|privacy|policy|"
    r"terms|processing of|recording|true and|accurate|truthful\w*)\b"
)
# The profile holds no answer to these, and told to leave them empty a model still made one up.
_NO_FACT = re.compile(
    r"\b(?:"
    # legal status beyond the right to work, promises to others, and what only the owner can tell an employer
    r"i-?9|citizen(?:s|ship)?(?! developer)|nationalit\w*|(?:permanent )?residen(?:t|cy)|refugee|protected person|"
    r"asylum|green card|itar|u\.?s\.? person|export controls?|controlled goods|opt|cpt|h-?1b|(?:current|legal) status|"
    r"immigration status|parrainage|migratorio|(?:which|what)\b.*\b(?:status|visa|permit)|refused|denied|"
    r"(?:hold|have|need|require) an? (?:\w+ ){0,2}permit|(?:hold|have) an? (?:\w+ ){0,3}visa|"
    r"non-?compete|non-?solicit\w*|post-employment|employment agreements?|covenants?|"
    r"(?:job )?offers?|gpa|grade point average|initials|start(?:ing)? month|month\b.*\bstart|"
    r"contact (?:your|my) (?:current |present |former )?(?:employer|manager|supervisor|references)|"
    r"(?:current|last|previous|present|minimum) (?:base )?(?:salary|compensation|pay)(?! expect)|(?:hourly|day) rate|"
    # crime, dismissal and reasons for leaving
    r"crimes?|felony|arrest\w*|offen[cs]es?|police|charged with|bankrupt\w*|fired|dismissed|terminated|let go|laid off|"
    r"(?:why|reasons?)\b.*\b(?:leav\w+|left|new role)|disciplinary|misconduct|"
    # health, family, leave and military service
    r"health|medical|illness|injur\w*|disab\w*|accommodations?|pregnan\w*|adhd|lift|children|care-?giver|"
    r"(?:maternity|paternity|parental) leave|gaps?|career break|time off|military|armed forces|navy|army|"
    # origin, age and beliefs
    r"indigen\w*|minorit\w*|origin|home country|grew up|first language|from abroad|of age|working age|how old|born|"
    r"(?:over|under|least) \d+|\d+ (?:or older|years old)|age (?:group|range)|marital|religio\w*|politic\w*|"
    r"languages?\b.*\b(?:speak\w*|spoken|fluent\w*)|(?:speak\w*|spoken|fluent\w*)\b.*\blanguages?"
    r")\b|\$ ?\d|^(?:start|end) date (?:month|year)\b|^age\b|your age\b"
)
_EXAMPLE = re.compile(r"\((?:e\.?g|i\.e|for example|such as|including)[^)]*\)")  # examples are not the question
# A check that a person is applying, and how this application was written: the owner alone can say.
_ABOUT_THE_APPLICANT = re.compile(
    r"\bhuman being\b|\ba robot\b|\bown work\b|\buse ai\b[^?]*\bappl|"
    r"\b(?:without|written (?:by|with)|generated (?:by|with)) ai\b"
)
# Contacts, links and names the model was never shown, so it would invent them.
_NOT_SHOWN = re.compile(
    r"\b(?:(?:home|street|mailing|postal) address|address line|postal code|zip code|phone number|your e-?mail|"
    r"e-?mail address|websites?|urls?|links?|portfolio|linkedin|github|twitter|"
    r"(?:preferred|full|legal|first|last|middle|given|family|your|candidate'?s?|applicant'?s?) (?:first )?names?|"
    r"surname|nick ?names?|name pronunciation)\b|^(?:names?|address)\W*$"
)
# A URL, email or @handle: the model never sees the candidate's links, so one it writes is invented.
_CONTACT = re.compile(
    r"https?://[^\s<>\"']+|\bwww\.[^\s<>\"']+|[\w.+-]+@[\w-]+(?:\.[\w-]+)+|(?<![\w.@])@\w{1,30}\b|"
    # scheme-less, lowercase only so "Node.js", "Next.js/React", "ASP.NET" stay prose: a common TLD, or any path
    r"\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|net|org|io|dev|me|ai|co|app|ca|xyz|tech|info|site|website|page|blog|online|link|us|uk)\b(?:/[^\s<>\"']*)?|"
    r"\b[a-z][a-z0-9-]*(?:\.[a-z][a-z0-9-]*)+/[^\s<>\"']*"  # letter-led labels: "3.13/3.12" is prose
)
MAX_ANSWER_CHARS = 2000


def is_legal_fact(label: str) -> bool:
    """The right to work or sponsorship: asked only where the profile holds the confirmed answer."""
    return bool(_LEGAL.search(normalize_label(label)))


def is_eeo(field: FormField) -> bool:
    return bool(_EEO.search(normalize_label(field.label))) or any(
        _EEO_OPTION.search(normalize_label(option)) for option in field.options
    )


def is_sensitive(label: str) -> bool:
    """What binds the owner or only the owner knows: listed first, and never taken from what a site filled in."""
    text = normalize_label(label)
    return any(pattern.search(text) for pattern in (_HARD, _EEO, _LEGAL, _BINDS, _NO_FACT))


def may_send(field: FormField) -> bool:
    """Whether the question itself may reach a model. Only English is recognised well enough to tell."""
    text = normalize_label(field.label)
    return bool(re.search(r"\w", text)) and not (
        any(c.isalpha() and not c.isascii() for c in text.replace("é", "e"))
        or is_eeo(field) or any(p.search(text) for p in (_HARD, _NOT_SHOWN, _ABOUT_THE_APPLICANT))
        or _NO_FACT.search(_EXAMPLE.sub(" ", text))
        or any(_ABOUT_THE_APPLICANT.search(normalize_label(option)) for option in field.options)
    )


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


def question_text(field: FormField) -> str:
    """The question as the form words it, without the option of a radio button and the required mark."""
    return (field.label.rpartition(" — ")[0] or field.label if field.group else field.label).rstrip(" *")


def may_ask(field: FormField) -> bool:
    """A required empty question a model may answer; the owner checks every answer before Submit."""
    return (
        field.required and field.visible and field.value.strip() in ("", "false") and field.kind != "file"
        and (field.kind != "select" or bool(field.options)) and may_send(field)
    )


def takes_several(field: FormField) -> bool:
    """Boxes to tick; the buttons of a radio group look the same, but only boxes have a list's name ("q[]")."""
    return field.group.endswith("[]")


def _bare(url: str) -> str:
    return re.sub(r"^(https?://)?(www\.)?", "", url.casefold()).rstrip("/.,;:)")


def invented_contact(value: str, candidate: Candidate) -> bool:
    """True when text names a URL, email or @handle that is not the candidate's own, or carries a placeholder."""
    own = {_bare(link.url) for link in candidate.links}
    if candidate.personal_info.email:
        own.add(candidate.personal_info.email.casefold())
    handles = {"@" + url.rsplit("/", 1)[-1] for url in own if "/" in url}
    named = {token.casefold() if token.startswith("@") else _bare(token) for token in _CONTACT.findall(value)}
    return has_placeholder(value) or not named <= own | handles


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
