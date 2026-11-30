"""ATS form-filling use case: 2-tier deterministic + batched Ollama Q&A + multi-step wizard & HITL pause."""

from __future__ import annotations

import asyncio
import json
import re
import secrets
from collections.abc import Awaitable, Callable, Sequence
from datetime import date
from pathlib import Path

from application.ports import BrowserFormDriver, CredentialStore, LLMClient, VerificationEmailReader
from application.prompts import FORM_FILL_PROMPT
from domain.application import (
    ApplicationRecord,
    FieldAnswer,
    FormField,
    FormFillOutcome,
    FormFillPlan,
    ProfileFieldKey,
    ProfileFieldPrompt,
    RetryPolicy,
    SiteCredential,
    is_hard_pii_question,
    resolve_deterministic_field,
)
from domain.candidate import Candidate
from domain.job import Job
from domain.text import (
    canonical_site_key,
    country_aliases,
    is_placeholder_option,
    normalize_text,
    resolve_option_with_fallback,
    strip_accents,
    subdivision_aliases,
)

MAX_WIZARD_STEPS = 5
MAX_INTRA_STEP_PASSES = 2
MAX_AUTH_STEPS = 6
MAX_CUSTOM_FIELDS_PER_CALL = 12
DEFAULT_RETRY_POLICY = RetryPolicy()

_SENSITIVE_LABEL_RE = re.compile(
    r"\b(?:ssn|sin(?:\s+number)?|social\s+security|social\s+insurance|date\s+of\s+birth|birth\s*date|"
    r"birth\w*|born|dob|"
    r"passport|driver'?s?\s+licen[cs]e|government\s+id|national\s+id|tax\s+id|"
    r"criminal|convict(?:ion|ed|ions)?|arrest\w*|felony|background\s+check|security\s+clearance|drug\s+test|"
    r"eeo|equal\s+employment|demographic|self[-\s]?identif\w*|gender|sex|pronouns?|race|ethnic\w*|hispanic|latino|"
    r"veteran|military\s+service|disabilit\w*|handicap|(?:visible|visual)\s+minorit\w*|"
    r"indigenous|aboriginal|first\s+nations|m[eé]tis|inuit|sexual\s+orientation|visa|sponsor\w*|"
    r"immigration\s+status|citizenship|citizens?|work\s+permit|permit\s+status|"
    r"credit\s+check|salary|compensation|pay\s+expectation|"
    r"(?:expected|desired)\s+(?:(?:annual|yearly|hourly|base)\s+)*pay|base\s+pay|pay\s+rate|"
    r"hourly\s+rate|wage|remuneration)\b",
    re.IGNORECASE,
)
_EEO_OR_LEGAL_CONSENT_RE = re.compile(
    r"\b(?:background\s+check|criminal|conviction|felony|drug\s+test|credit\s+check|"
    r"eeo|equal\s+employment|demographic|self[-\s]?identif|veteran|disability|race|ethnicity|gender|sexual\s+orientation)\b",
    re.IGNORECASE,
)
_DEMOGRAPHIC_LABEL_RE = re.compile(
    r"\b(?:eeo|equal\s+employment|demographic|self[-\s]?identif\w*|gender|sex|pronouns?|race|ethnic\w*|"
    r"hispanic|latino|veteran|military\s+service|disabilit\w*|handicap|(?:visible|visual)\s+minorit\w*|"
    r"indigenous|aboriginal|first\s+nations|m[eé]tis|inuit|sexual\s+orientation)\b", re.IGNORECASE,
)
_COMPENSATION_LABEL_RE = re.compile(
    r"\b(?:salary|compensation|pay\s+expectation|(?:expected|desired)\s+(?:(?:annual|yearly|hourly|base)\s+)*pay|"
    r"base\s+pay|pay\s+rate|hourly\s+rate|wage|remuneration)\b", re.IGNORECASE,
)
_ACCURACY_CONSENT_RE = re.compile(
    r"\b(?:certify|accurate|truthful|true\s+and\s+complete|privacy\s+(?:policy|notice|statement)|"
    r"terms\s+(?:of\s+use|and\s+conditions)|acknowledge|data\s+processing|consent\s+to\s+(?:the\s+)?(?:privacy|processing|terms))\b",
    re.IGNORECASE,
)
_STANDALONE_CONFIRM_CHECKBOX_RE = re.compile(
    r"^(?:yes\s*,?\s*)?(?:i\s+)?(?:confirm|agree|accept|acknowledge|understand)"
    r"(?:\s+(?:all|the\s+above|and\s+(?:agree|accept|continue)))?$",
    re.IGNORECASE,
)
_REPEATER_SECTION_RE = re.compile(r"^(work_experience|education)_(\d+)$")
_PHONE_COUNTRY_CODE_TOKENS = (
    "country code",
    "phone code",
    "country phone code",
    "dial code",
    "calling code",
    "international code",
)
_MONTH_NAMES = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)

_LABEL_NOISE_RE = re.compile(r"\((?:required|optional)\)|[*:]", re.IGNORECASE)
_APOSTROPHE_RE = re.compile(r"['’]")
_PROVINCE_LABELS = frozenset(
    {"province", "state", "province/state", "state/province", "province or territory", "province/territory"}
)
_COUNTRY_LABELS = frozenset({"country", "country/region", "country or region"})
_STREET_ADDRESS_LABELS = frozenset(
    {
        "address",
        "street",
        "street address",
        "street address 1",
        "street address line 1",
        "street number and name",
        "address line 1",
        "address 1",
        "home address",
        "mailing address",
        "residential address",
        "current address",
        "physical address",
    }
)
_STREET_NUMBER_LABELS = frozenset(
    {"street number", "street no", "street no.", "street num", "house number", "building number", "civic number"}
)
_STREET_NAME_LABELS = frozenset({"street name"})
_APARTMENT_LABELS = frozenset(
    {
        "address line 2",
        "address 2",
        "street address 2",
        "street address line 2",
        "apartment",
        "apartment number",
        "apartment no",
        "apartment no.",
        "apt",
        "apt.",
        "apt #",
        "apt number",
        "unit",
        "unit #",
        "unit number",
        "suite",
        "suite #",
        "suite number",
        "apt/suite",
        "apt / suite",
        "apt/unit",
        "apt / unit",
        "apartment/suite",
        "apartment / suite",
        "apartment/unit",
        "apartment / unit",
        "apt/suite/unit",
        "apt / suite / unit",
        "apartment/suite/unit",
        "apartment / suite / unit",
        "apartment, suite, unit",
        "apartment, suite, etc.",
    }
)
_LOCATION_LABELS = frozenset(
    {
        "city",
        "location",
        "current city",
        "current location",
        "your location",
        "home location",
        "town/city",
        "city/town",
        "city/location",
        "location (city)",
        "location city",
        "city state",
        "city, state",
        "city province",
        "city, province",
        "city/state",
        "city/province",
        "search location",
        "location search",
        "search city",
        "city search",
        "search for a location",
        "search for a city",
        "enter your city",
        "enter your location",
    }
)
_NON_RESUME_FILE_TOKENS = (
    "transcript",
    "portfolio",
    "work sample",
    "writing sample",
    "certificate",
    "diploma",
    "license",
    "photo",
    "headshot",
)
_GENERIC_FILE_TOKENS = (
    "select file",
    "choose file",
    "drop file",
    "drop or select",
    "drag and drop",
    "upload",
    "attach",
    "browse",
    "file",
    "document",
)


def _is_field_already_filled(field: FormField) -> bool:
    """Return True when a field already holds a non-placeholder value populated by the user or ATS."""
    raw = (field.current_value or "").strip()
    if not raw:
        return False
    if field.field_type == "select":
        return not is_placeholder_option(raw)
    return True


def _is_unanswered_radio(field: FormField) -> bool:
    """Return True when a radio group has no pre-selected choice and must be answered or escalated."""
    return field.field_type == "radio" and not _is_field_already_filled(field)


def _coerce_answer_value(field: FormField, value: str | bool | list[str]) -> str | bool | list[str] | None:
    """Map boolean LLM answers on Yes/No radio groups to the matching extracted option string."""
    if isinstance(value, list):
        cleaned = [str(item).strip() for item in value if str(item).strip()]
        return cleaned or None
    if field.field_type == "radio" and isinstance(value, bool) and field.options:
        return _pick_option(field.options, ("Yes",) if value else ("No",))
    return value


def _clean_field_label(raw: str) -> str:
    """Normalize an ATS field label, stripping required markers ('*', '(Required)'), apostrophes, and accents."""
    no_apos = _APOSTROPHE_RE.sub("", strip_accents(raw or ""))
    cleaned = _LABEL_NOISE_RE.sub(" ", no_apos)
    return normalize_text(cleaned)


def _is_sensitive_field(field: FormField) -> bool:
    """Return True when a sensitive field must be left for human review."""
    context = " ".join((field.label, field.placeholder, field.section, field.selector, *field.options))
    return bool(_SENSITIVE_LABEL_RE.search(re.sub(r"[_-]+", " ", context)))


def _find_social_url(candidate: Candidate, *keywords: str) -> str | None:
    for social in candidate.social_links:
        combined = normalize_text(f"{social.website_name} {social.link} {social.purpose}")
        if any(kw in combined for kw in keywords):
            return social.link.strip()
    return None


def _pick_option(
    options: Sequence[str],
    candidates: Sequence[str],
    *,
    allow_not_listed_fallback: bool = False,
) -> str | None:
    """Pick the best matching option label from `options`, or return `candidates[0]` for unopened ARIA listboxes."""
    if not candidates:
        return None
    if not options:
        return candidates[0]
    return resolve_option_with_fallback(
        options,
        candidates,
        allow_not_listed_fallback=allow_not_listed_fallback,
    )


def _parse_date_parts(raw: date | str | None) -> tuple[int, int, int] | None:
    """Parse a date object or ISO-like string ('YYYY', 'YYYY-MM', 'YYYY-MM-DD') into (year, month, day)."""
    if raw is None:
        return None
    if isinstance(raw, date):
        return (raw.year, raw.month, raw.day)
    text = raw.strip()
    if not text or text.casefold() in {"present", "current", "now"}:
        return None
    m = re.match(r"^(\d{4})(?:[-/](\d{1,2}))?(?:[-/](\d{1,2}))?$", text)
    if not m:
        return None
    year = int(m.group(1))
    month = int(m.group(2)) if m.group(2) else 1
    day = int(m.group(3)) if m.group(3) else 1
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return None
    return (year, month, day)


def _format_date_value(raw: date | str | None, field: FormField, *, part: str = "") -> str | None:
    """Format a date to match placeholder/label/options (ISO, US/EU, MM/YYYY, or Month/Year)."""
    parts = _parse_date_parts(raw)
    if parts is None:
        return None
    year, month, day = parts
    hint = f"{field.placeholder} {field.label}".casefold()

    if part == "month" or ("month" in hint and "year" not in hint and "dd" not in hint):
        month_name = _MONTH_NAMES[month - 1]
        candidates = (month_name, month_name[:3], f"{month:02d}", str(month))
        if field.options:
            return _pick_option(field.options, candidates, allow_not_listed_fallback=False)
        return f"{month:02d}"

    if part == "year" or ("year" in hint and "month" not in hint and "mm" not in hint):
        year_str = str(year)
        return _pick_option(field.options, (year_str,), allow_not_listed_fallback=False) if field.options else year_str

    if field.field_type == "date" or "yyyy-mm-dd" in hint:
        return f"{year:04d}-{month:02d}-{day:02d}"
    if "dd/mm/yyyy" in hint:
        return f"{day:02d}/{month:02d}/{year:04d}"
    if "mm/dd/yyyy" in hint:
        return f"{month:02d}/{day:02d}/{year:04d}"
    if "mm/yyyy" in hint or "mm-yyyy" in hint:
        return f"{month:02d}/{year:04d}"
    return f"{year:04d}-{month:02d}-{day:02d}"


def _split_phone_number(phone: str | None) -> tuple[str, str]:
    """Split a phone number into (country_code, 10-digit national number) when applicable."""
    raw = (phone or "").strip()
    if not raw:
        return "", ""
    digits = re.sub(r"\D", "", raw)
    if len(digits) == 11 and digits.startswith("1"):
        return "+1", digits[1:]
    if len(digits) == 10:
        return "+1", digits
    if raw.startswith("+") and len(digits) > 10:
        return f"+{digits[:-10]}", digits[-10:]
    return "", raw


def _match_repeater_field(field: FormField, candidate: Candidate, label: str) -> FieldAnswer | None:
    """Map work_experience_<i> and education_<i> fields directly from candidate history (0 LLM tokens)."""
    m = _REPEATER_SECTION_RE.match((field.section or "").strip())
    if not m:
        return None
    kind, idx = m.group(1), int(m.group(2))

    if kind == "work_experience":
        if idx >= len(candidate.experience):
            return None
        exp = candidate.experience[idx]
        is_current = (exp.end or "").strip().casefold() in {"present", "current", "now"}
        if field.field_type == "checkbox" and any(
            tok in label for tok in ("currently work", "current role", "present")
        ):
            return FieldAnswer(selector=field.selector, value=is_current)
        if any(tok in label for tok in ("job title", "title", "position", "role")):
            return FieldAnswer(selector=field.selector, value=exp.title) if exp.title else None
        if any(tok in label for tok in ("company", "employer", "organization")):
            return FieldAnswer(selector=field.selector, value=exp.company) if exp.company else None
        if any(tok in label for tok in ("location", "city")):
            return FieldAnswer(selector=field.selector, value=exp.location) if exp.location else None
        if any(tok in label for tok in ("description", "summary", "responsibilit")):
            desc = "\n".join(exp.key_takeaways).strip()
            return FieldAnswer(selector=field.selector, value=desc) if desc else None
        if any(tok in label for tok in ("start", "from")):
            part = "month" if "month" in label else ("year" if "year" in label else "")
            val = _format_date_value(exp.start, field, part=part)
            return FieldAnswer(selector=field.selector, value=val) if val else None
        if any(tok in label for tok in ("end", "to")):
            if is_current:
                return FieldAnswer(selector=field.selector, value=None, needs_human=False)
            part = "month" if "month" in label else ("year" if "year" in label else "")
            val = _format_date_value(exp.end, field, part=part)
            return FieldAnswer(selector=field.selector, value=val) if val else None
        return None

    if kind == "education":
        if idx >= len(candidate.education):
            return None
        edu = candidate.education[idx]
        if any(tok in label for tok in ("school", "university", "college", "institution")):
            return FieldAnswer(selector=field.selector, value=edu.school) if edu.school else None
        if any(tok in label for tok in ("field of study", "major", "discipline", "program", "specialization")):
            return FieldAnswer(selector=field.selector, value=edu.field_of_study) if edu.field_of_study else None
        if any(tok in label for tok in ("degree", "education level", "level")):
            degree_cands = [c for c in (edu.degree, edu.level) if c]
            if not degree_cands:
                return None
            val = (
                _pick_option(field.options, degree_cands, allow_not_listed_fallback=True)
                if field.field_type == "select"
                else degree_cands[0]
            )
            return FieldAnswer(selector=field.selector, value=val) if val else None
        if any(tok in label for tok in ("start", "from")):
            part = "month" if "month" in label else ("year" if "year" in label else "")
            val = _format_date_value(edu.start, field, part=part)
            return FieldAnswer(selector=field.selector, value=val) if val else None
        if any(tok in label for tok in ("end", "to", "graduation", "grad")):
            part = "month" if "month" in label else ("year" if "year" in label else "")
            val = _format_date_value(edu.end, field, part=part)
            return FieldAnswer(selector=field.selector, value=val) if val else None
        return None

    return None


def match_standard_field(
    field: FormField,
    candidate: Candidate,
    *,
    resume_pdf: Path | str | None = None,
    cover_letter_pdf: Path | str | None = None,
    allow_generic_resume: bool = True,
    account_email_override: str | None = None,
    has_phone_country_code: bool = False,
) -> FieldAnswer | None:
    """Deterministically map contact, date, phone, consent, repeater, and file fields (0 LLM tokens)."""
    label = _clean_field_label(field.label)

    if field.section:
        repeater_answer = _match_repeater_field(field, candidate, label)
        if repeater_answer is not None:
            return repeater_answer

    if field.field_type == "checkbox":
        if _EEO_OR_LEGAL_CONSENT_RE.search(field.label):
            return FieldAnswer(
                selector=field.selector,
                value=None,
                needs_human=True,
                reason="EEO or background-check consent requires human review.",
            )
        if _ACCURACY_CONSENT_RE.search(field.label) or _STANDALONE_CONFIRM_CHECKBOX_RE.match(label):
            return FieldAnswer(selector=field.selector, value=True)
        return None

    if field.is_multi_select and any(tok in label for tok in ("skill", "competenc", "technolog", "tool")):
        raw_skills = list(dict.fromkeys(s.name for s in candidate.skills if s.status != "Missing"))[:15]
        if field.options:
            matched_skills = [
                picked
                for skill_name in raw_skills
                if (picked := _pick_option(field.options, (skill_name,), allow_not_listed_fallback=False)) is not None
            ]
            skills_out = list(dict.fromkeys(matched_skills))
        else:
            skills_out = raw_skills
        return FieldAnswer(selector=field.selector, value=skills_out) if skills_out else None

    if field.field_type == "file":
        if "cover" in label:
            if cover_letter_pdf is not None:
                return FieldAnswer(selector=field.selector, value=str(cover_letter_pdf))
            return FieldAnswer(
                selector=field.selector,
                value=None,
                needs_human=field.required,
                reason="Cover letter PDF not provided.",
            )
        if any(tok in label for tok in _NON_RESUME_FILE_TOKENS):
            return FieldAnswer(
                selector=field.selector,
                value=None,
                needs_human=field.required,
                reason=f"Attachment '{field.label}' requires manual upload.",
            )
        is_explicit_resume = any(tok in label for tok in ("resume", "cv", "autofill", "curriculum vitae"))
        is_generic_upload = (
            allow_generic_resume
            and (not label or any(tok in label for tok in _GENERIC_FILE_TOKENS))
            and not any(tok in label for tok in ("additional", "other", "supporting"))
        )
        if is_explicit_resume or is_generic_upload:
            if resume_pdf is not None:
                return FieldAnswer(selector=field.selector, value=str(resume_pdf))
            return FieldAnswer(
                selector=field.selector,
                value=None,
                needs_human=True,
                reason="Résumé PDF not provided.",
            )
        return FieldAnswer(
            selector=field.selector,
            value=None,
            needs_human=field.required,
            reason="Additional attachment slot left for human review.",
        )

    if field.field_type in ("date", "text", "select") and any(
        tok in label
        for tok in (
            "start date",
            "available date",
            "date available",
            "earliest start",
            "when can you start",
            "todays date",
            "application date",
            "current date",
            "available month",
            "available year",
            "start month",
            "start year",
        )
    ):
        part = "month" if "month" in label else ("year" if "year" in label else "")
        formatted = _format_date_value(date.today(), field, part=part)
        return FieldAnswer(selector=field.selector, value=formatted) if formatted else None

    if any(tok in label for tok in _PHONE_COUNTRY_CODE_TOKENS) and candidate.phone_number:
        cc, _ = _split_phone_number(candidate.phone_number)
        if cc:
            if field.field_type == "select":
                cc_num = cc.lstrip("+")
                cands = [cc, f"Canada ({cc})", f"United States ({cc})", cc_num]
                picked = _pick_option(field.options, cands, allow_not_listed_fallback=True)
                return FieldAnswer(selector=field.selector, value=picked) if picked else None
            return FieldAnswer(selector=field.selector, value=cc)

    if field.field_type == "select":
        if candidate.location is not None:
            if label in _COUNTRY_LABELS and candidate.location.country_code:
                picked = _pick_option(
                    field.options,
                    country_aliases(candidate.location.country_code),
                    allow_not_listed_fallback=True,
                )
                return FieldAnswer(selector=field.selector, value=picked) if picked else None
            if label in _PROVINCE_LABELS and candidate.location.province:
                aliases = subdivision_aliases(candidate.location.province, candidate.location.country_code)
                picked = _pick_option(field.options, aliases, allow_not_listed_fallback=True)
                return FieldAnswer(selector=field.selector, value=picked) if picked else None
            if label in _LOCATION_LABELS and candidate.location.city:
                picked = _pick_option(field.options, (candidate.location.city,), allow_not_listed_fallback=True)
                return FieldAnswer(selector=field.selector, value=picked) if picked else None
        if label in {"phone device type", "phone type", "device type"} and candidate.phone_number:
            picked = _pick_option(field.options, ("Mobile", "Cell", "Cellular"), allow_not_listed_fallback=True)
            return FieldAnswer(selector=field.selector, value=picked) if picked else None
        return None

    if field.field_type not in ("text", "textarea"):
        return None

    if "first name" in label or label in {"first", "given name", "given names", "legal first name"}:
        return FieldAnswer(selector=field.selector, value=candidate.first_name)
    if "middle name" in label or label in {"middle", "middle initial", "legal middle name"}:
        middle = (candidate.middle_name or "").strip()
        if middle:
            val = middle[0] if "initial" in label else middle
            return FieldAnswer(selector=field.selector, value=val)
        return FieldAnswer(
            selector=field.selector,
            value=None,
            needs_human=field.required,
            reason="Middle name not provided in résumé.",
        )
    if "last name" in label or label in {"last", "surname", "family name", "legal last name"}:
        return FieldAnswer(selector=field.selector, value=candidate.last_name)
    if label in {"name", "full name", "your name", "legal name"}:
        return FieldAnswer(selector=field.selector, value=candidate.full_name)
    if "email" in label and not any(tok in label for tok in ("code", "passcode", "otp", "verify your")):
        effective_email = (account_email_override or "").strip() or (candidate.email or "").strip()
        return FieldAnswer(selector=field.selector, value=effective_email) if effective_email else None
    if any(tok in label for tok in ("phone", "mobile", "telephone")) and not any(
        skip in label for skip in ("extension", "ext", "device type", "phone type", "phone code", "country code")
    ):
        if not candidate.phone_number:
            return None
        _, national = _split_phone_number(candidate.phone_number)
        use_national = (
            has_phone_country_code
            or candidate.phone_number.strip().startswith("+")
            or "10-digit" in field.placeholder.casefold()
            or "local" in label
        )
        return FieldAnswer(selector=field.selector, value=national if use_national else candidate.phone_number)
    if "linkedin" in label:
        url = _find_social_url(candidate, "linkedin")
        return FieldAnswer(selector=field.selector, value=url) if url else None
    if "github" in label or "gitlab" in label:
        url = _find_social_url(candidate, "github", "gitlab")
        return FieldAnswer(selector=field.selector, value=url) if url else None
    if any(tok in label for tok in ("portfolio", "website", "personal site")):
        url = _find_social_url(candidate, "portfolio", "personal", "vercel", "netlify")
        return FieldAnswer(selector=field.selector, value=url) if url else None

    if label in _STREET_NUMBER_LABELS:
        num = candidate.location.street_number if candidate.location is not None else None
        if num is not None:
            return FieldAnswer(selector=field.selector, value=str(num))
        return FieldAnswer(
            selector=field.selector,
            value=None,
            needs_human=field.required,
            reason="Street number not provided in résumé.",
        )
    if label in _STREET_NAME_LABELS:
        street_name = (candidate.location.street_name or "").strip() if candidate.location is not None else ""
        if street_name:
            return FieldAnswer(selector=field.selector, value=street_name)
        return FieldAnswer(
            selector=field.selector,
            value=None,
            needs_human=field.required,
            reason="Street name not provided in résumé.",
        )
    if label in _APARTMENT_LABELS:
        apt = (candidate.location.apartment or "").strip() if candidate.location is not None else ""
        if apt:
            return FieldAnswer(selector=field.selector, value=apt)
        return FieldAnswer(
            selector=field.selector,
            value=None,
            needs_human=field.required,
            reason="Apartment/unit not provided in résumé.",
        )
    if label in _STREET_ADDRESS_LABELS:
        street = candidate.location.street_address if candidate.location is not None else None
        if street:
            return FieldAnswer(selector=field.selector, value=street)
        return FieldAnswer(
            selector=field.selector,
            value=None,
            needs_human=field.required,
            reason="Street address not provided in résumé.",
        )
    if any(tok in label for tok in ("postal", "zip", "postcode")):
        postal = (candidate.location.postal_code or "").strip() if candidate.location is not None else ""
        if postal:
            return FieldAnswer(selector=field.selector, value=postal)
        return FieldAnswer(
            selector=field.selector,
            value=None,
            needs_human=field.required,
            reason="Postal code not provided in résumé.",
        )

    if candidate.location is not None:
        if label in _LOCATION_LABELS and candidate.location.city:
            return FieldAnswer(selector=field.selector, value=candidate.location.city)
        if label in _PROVINCE_LABELS and candidate.location.province:
            return FieldAnswer(selector=field.selector, value=candidate.location.province)
        if label in _COUNTRY_LABELS and candidate.location.country_code:
            aliases = country_aliases(candidate.location.country_code)
            return FieldAnswer(selector=field.selector, value=aliases[0]) if aliases else None

    return None


def _build_form_context(candidate: Candidate, job: Job) -> tuple[str, str]:
    """Build compact JSON contexts for custom screening Q&A without dumping raw clutter."""
    candidate_ctx = json.dumps(
        {
            "name": candidate.full_name,
            "seniority": candidate.seniority,
            "years_experience": candidate.estimated_years_experience(),
            "location": candidate.location.model_dump(exclude_none=True) if candidate.location else None,
            "past_employers": [e.company for e in candidate.experience],
            "skills": [s.name for s in candidate.skills if s.status != "Missing"][:25],
            "education": [
                f"{e.degree} {e.field_of_study} ({e.school}, {e.level})".strip() for e in candidate.education
            ],
            "certifications": [c.name for c in candidate.certifications],
            "languages": candidate.languages,
            "interests": candidate.interests,
            "work_authorizations": [wa.model_dump(exclude_none=True) for wa in candidate.work_authorizations],
            "desired_compensation": (
                candidate.desired_compensation.model_dump(exclude_none=True)
                if candidate.desired_compensation is not None
                else None
            ),
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )
    job_ctx = json.dumps(
        {
            "title": job.title,
            "company": job.company,
            "location": job.location.city if job.location else None,
            "work_mode": job.work_mode,
            "required_skills": job.required_skills,
            "compensation": (job.compensation.model_dump(exclude_none=True) if job.compensation is not None else None),
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return candidate_ctx, job_ctx


def _append_unique(target: list[str], item: str) -> None:
    if item and item not in target:
        target.append(item)


def generate_strong_password(length: int = 16, *, safe_specials: bool = False) -> str:
    """Generate a cryptographically random password meeting strict ATS complexity rules."""
    upper = "ABCDEFGHJKLMNPQRSTUVWXYZ"
    lower = "abcdefghijkmnopqrstuvwxyz"
    digits = "23456789"
    special = "!@#$%" if safe_specials else "!@#$%*-_=+?"
    required = [
        *(secrets.choice(upper) for _ in range(3)),
        *(secrets.choice(lower) for _ in range(3)),
        *(secrets.choice(digits) for _ in range(3)),
        *(secrets.choice(special) for _ in range(3)),
    ]
    pool = upper + lower + digits + special
    chars = required + [secrets.choice(pool) for _ in range(max(length - len(required), 0))]
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


async def _handle_auth_gate(
    job: Job,
    candidate: Candidate,
    *,
    browser: BrowserFormDriver,
    credentials: CredentialStore | None,
    email_verifier: VerificationEmailReader | None,
    resume_pdf: Path | str | None,
    account_email_override: str | None = None,
) -> tuple[bool, str | None]:
    """Handle Workday/ATS Sign In, Create Account (saving to `credentials/`), and email verification."""
    assert job.job_url is not None
    site_key = canonical_site_key(job.job_url)
    verifier_email = (email_verifier.account_email() or "").strip() if email_verifier is not None else ""
    candidate_email = (
        (account_email_override or "").strip() or (candidate.email or "").strip() or verifier_email or None
    )
    pending_cred: SiteCredential | None = None
    saw_auth_screen = False

    for auth_step in range(MAX_AUTH_STEPS + 1):
        blocker = await browser.detect_blocker()
        if blocker:
            return False, blocker

        screen = await browser.detect_auth_screen()
        if screen is None:
            if saw_auth_screen and pending_cred is None and credentials is not None:
                capture = getattr(browser, "capture_browser_login", None)
                if capture is not None:
                    captured = await capture(site_key)
                    if captured is not None and captured.site_key == site_key:
                        credentials.save(captured)
            if pending_cred is not None and credentials is not None and not pending_cred.verified:
                pending_cred = pending_cred.model_copy(update={"verified": True})
                credentials.save(pending_cred)
            if pending_cred is not None:
                await browser.enter_application_form(prefer_autofill=resume_pdf is not None)
            return True, None
        saw_auth_screen = True
        if auth_step >= MAX_AUTH_STEPS:
            break

        stored = None
        if credentials is not None and screen in {"sign_in", "create_account"}:
            needs = getattr(credentials, "needs_credentials", None)
            stored = needs(site_key, screen)[1] if needs is not None else credentials.get(site_key, candidate_email)
        if screen == "sign_in":
            if stored is not None:
                try:
                    status, msg = await browser.submit_sign_in(stored.email, stored.password)
                except Exception as exc:
                    return False, f"ATS sign-in interrupted ({exc}) — check browser window, then enter 'retry'"
                if status == "blocker":
                    return False, msg
                if status == "error":
                    return False, (
                        f"ATS sign-in failed ({msg}) — sign in inside the browser window, "
                        "then enter 'retry' to auto-fill"
                    )
                pending_cred = stored
                continue

            try:
                switched = await browser.switch_to_auth_mode("create_account")
            except Exception as exc:
                return False, f"Could not switch to Create Account ({exc}) — resolve in browser, then enter 'retry'"
            if switched:
                continue
            return False, ("ATS sign-in required — sign in inside the browser window, then enter 'retry' to auto-fill")

        if screen == "create_account":
            if not candidate_email:
                return False, (
                    "Candidate email missing in résumé and email MCP configuration — create account manually, "
                    "then enter 'retry' to auto-fill"
                )
            existing = stored
            if existing is not None:
                try:
                    switched = await browser.switch_to_auth_mode("sign_in")
                except Exception as exc:
                    return False, f"Could not switch to Sign In ({exc}) — resolve in browser, then enter 'retry'"
                if switched:
                    continue
                return False, (
                    f"Stored credentials exist for {candidate_email} — switch to Sign In inside the browser "
                    "window, then enter 'retry' to auto-fill"
                )

            password = generate_strong_password()
            new_cred = SiteCredential(
                site_key=site_key,
                login_url=job.job_url,
                email=candidate_email,
                password=password,
                verified=False,
            )
            if credentials is not None:
                credentials.save(new_cred)
                pending_cred = new_cred

            try:
                status, msg = await browser.submit_create_account(candidate_email, password)
            except Exception as exc:
                return False, f"Account creation interrupted ({exc}) — check browser window, then enter 'retry'"
            if status == "error":
                fallback_password = generate_strong_password(safe_specials=True)
                fallback_cred = new_cred.model_copy(update={"password": fallback_password})
                if credentials is not None:
                    credentials.save(fallback_cred)
                    pending_cred = fallback_cred
                try:
                    status, msg = await browser.submit_create_account(candidate_email, fallback_password)
                except Exception as exc:
                    return False, f"Account creation interrupted ({exc}) — check browser window, then enter 'retry'"
            if status == "already_exists":
                if credentials is not None:
                    credentials.delete(site_key, candidate_email)
                return False, (
                    f"Account already exists for {candidate_email} — sign in inside the browser window, "
                    "then enter 'retry' to auto-fill"
                )
            if status == "blocker":
                return False, msg
            if status == "error":
                if credentials is not None:
                    credentials.delete(site_key, candidate_email)
                return False, f"Account creation failed ({msg}) — resolve in browser window, then enter 'retry'"
            continue

        if screen == "email_verification":
            return False, "Email verification required — complete it manually in the browser window"

    return False, "ATS account verification did not complete — check the open browser window, then enter 'retry'"


async def fill_application_outcome(
    job: Job,
    candidate: Candidate,
    *,
    browser: BrowserFormDriver,
    llm: LLMClient,
    resume_pdf: Path | str | None = None,
    cover_letter_pdf: Path | str | None = None,
    credentials: CredentialStore | None = None,
    email_verifier: VerificationEmailReader | None = None,
    account_email_override: str | None = None,
    skipped_profile_keys: frozenset[ProfileFieldKey] = frozenset(),
    resume_existing_page: bool = False,
    resume_current_page: bool = False,
) -> FormFillOutcome:
    """Open or resume an ATS application, run 2-tier deterministic + LLM filling, and pause on prompts or Submit."""
    if not job.job_url:
        raise ValueError("Job.job_url is required to fill an application")

    resume_live = resume_existing_page or resume_current_page
    resuming_live_page = resume_live and await browser.has_active_page()
    if not resuming_live_page:
        if job.compensation is None:
            posting = await browser.read_job_posting(job.job_url)
            jd_text = str(posting.get("description") or "")
            if jd_text:
                job = job.with_inferred_compensation(jd_text)
        else:
            await browser.open(job.job_url)
        await browser.enter_application_form(prefer_autofill=resume_pdf is not None)
    else:
        if (
            await browser.detect_blocker() is None
            and await browser.detect_auth_screen() is None
            and not await browser.has_final_submit()
            and not await browser.extract_fields()
        ):
            await browser.enter_application_form(prefer_autofill=resume_pdf is not None)

    unanswered: list[str] = []
    eligibility_blockers: list[str] = []
    validation_errors: list[str] = []
    seen_step_signatures: set[tuple[tuple[str, str, str], ...]] = set()
    any_interacted = False
    candidate_ctx: str | None = None
    job_ctx: str | None = None

    auth_ok, auth_msg = await _handle_auth_gate(
        job,
        candidate,
        browser=browser,
        credentials=credentials,
        email_verifier=email_verifier,
        resume_pdf=resume_pdf,
        account_email_override=account_email_override,
    )
    if not auth_ok:
        if auth_msg:
            _append_unique(unanswered, auth_msg)
        return FormFillOutcome(
            record=ApplicationRecord(
                job_url=job.job_url,
                company=job.company,
                title=job.title,
                status="ready",
                resume_pdf=str(resume_pdf) if resume_pdf is not None else None,
                cover_letter_pdf=str(cover_letter_pdf) if cover_letter_pdf is not None else None,
                unanswered_fields=unanswered,
                eligibility_blockers=eligibility_blockers,
            )
        )

    for step in range(MAX_WIZARD_STEPS):
        blocker = await browser.detect_blocker()
        if blocker:
            _append_unique(unanswered, blocker)
            break

        if await browser.detect_auth_screen() is not None:
            auth_ok, auth_msg = await _handle_auth_gate(
                job,
                candidate,
                browser=browser,
                credentials=credentials,
                email_verifier=email_verifier,
                resume_pdf=resume_pdf,
                account_email_override=account_email_override,
            )
            if not auth_ok:
                if auth_msg:
                    _append_unique(unanswered, auth_msg)
                break
            if not await browser.has_final_submit():
                await browser.enter_application_form(prefer_autofill=resume_pdf is not None)

        fields = await browser.extract_fields()
        at_final_submit = await browser.has_final_submit()
        if not fields:
            if at_final_submit:
                break
            if await browser.advance_step():
                any_interacted = True
                continue
            if step == 0 and not any_interacted:
                _append_unique(unanswered, "Application form fields were not detected — check the open browser window")
            break

        step_sig = tuple((f.selector, f.label, f.field_type) for f in fields)
        if step_sig in seen_step_signatures:
            break
        seen_step_signatures.add(step_sig)

        if hasattr(browser, "expand_repeater_section"):
            repeater_max: dict[str, int] = {}
            for fld in fields:
                m_rep = _REPEATER_SECTION_RE.match((fld.section or "").strip())
                if m_rep:
                    r_kind, r_idx = m_rep.group(1), int(m_rep.group(2))
                    repeater_max[r_kind] = max(repeater_max.get(r_kind, -1), r_idx)
            expanded_any = False
            for r_kind, target_count in (
                ("work_experience", len(candidate.experience)),
                ("education", len(candidate.education)),
            ):
                if r_kind in repeater_max and target_count > repeater_max[r_kind] + 1:
                    added = await browser.expand_repeater_section(r_kind, target_count)
                    if added > 0:
                        expanded_any = True
            if expanded_any:
                fields = await browser.extract_fields()
                seen_step_signatures.add(tuple((f.selector, f.label, f.field_type) for f in fields))

        is_file_only_step = all(f.field_type == "file" for f in fields)
        uploaded_resume_on_step = False
        step_unanswered: list[str] = []
        answered_selectors: set[str] = set()
        resume_assigned = False

        for intra_pass in range(MAX_INTRA_STEP_PASSES):
            if intra_pass > 0:
                refreshed = await browser.extract_fields()
                new_fields = [f for f in refreshed if f.selector not in answered_selectors]
                if not new_fields:
                    break
                fields = refreshed

            field_by_selector = {f.selector: f for f in fields}
            has_phone_country_code = any(
                any(tok in _clean_field_label(f.label) for tok in _PHONE_COUNTRY_CODE_TOKENS) for f in fields
            )
            answers: list[FieldAnswer] = []
            custom_fields: list[FormField] = []
            locked_selectors: set[str] = set(answered_selectors)
            pending_prompts: list[ProfileFieldPrompt] = []
            seen_prompt_keys: set[ProfileFieldKey] = set()

            for field in fields:
                if field.selector in answered_selectors:
                    continue
                tier1 = resolve_deterministic_field(field, candidate, job, skipped_keys=skipped_profile_keys)
                context = " ".join((field.label, field.placeholder, field.section, field.selector, *field.options))
                # Willingness to undergo a background check is a profile preference, but
                # any other hard-PII signal in the same field still requires a human.
                if isinstance(tier1, FieldAnswer) and tier1.reason.startswith("profile:background_"):
                    context = re.sub(r"background\s+check", "", context, flags=re.IGNORECASE)
                if is_hard_pii_question(context):
                    locked_selectors.add(field.selector)
                    answers.append(
                        FieldAnswer(
                            selector=field.selector,
                            value=None,
                            needs_human=True,
                            reason="Sensitive field requires human review.",
                        )
                    )
                    continue
                if _COMPENSATION_LABEL_RE.search(context):
                    tier1 = None
                if (resuming_live_page or intra_pass > 0) and _is_field_already_filled(field):
                    answered_selectors.add(field.selector)
                    locked_selectors.add(field.selector)
                    if field.field_type == "file":
                        cleaned_lbl = _clean_field_label(field.label)
                        if "cover" not in cleaned_lbl and not any(
                            tok in cleaned_lbl for tok in _NON_RESUME_FILE_TOKENS
                        ):
                            resume_assigned = True
                    continue

                if isinstance(tier1, ProfileFieldPrompt):
                    locked_selectors.add(field.selector)
                    if tier1.key not in seen_prompt_keys:
                        seen_prompt_keys.add(tier1.key)
                        pending_prompts.append(tier1)
                    _append_unique(step_unanswered, field.label or field.selector)
                    continue
                if isinstance(tier1, FieldAnswer):
                    locked_selectors.add(field.selector)
                    answers.append(tier1)
                    continue

                if _is_sensitive_field(field):
                    locked_selectors.add(field.selector)
                    decline = None
                    if _DEMOGRAPHIC_LABEL_RE.search(field.label):
                        decline = next(
                            (option for option in field.options if re.search(
                                r"\b(?:prefer\s+not|decline|do\s+not\s+wish|don't\s+wish|choose\s+not)\b",
                                option, re.IGNORECASE,
                            )),
                            None,
                        )
                    answers.append(FieldAnswer(
                        selector=field.selector, value=decline, needs_human=decline is None,
                        reason="profile_default:decline" if decline else "Sensitive field requires human review.",
                    ))
                    continue

                direct = match_standard_field(
                    field,
                    candidate,
                    resume_pdf=resume_pdf,
                    cover_letter_pdf=cover_letter_pdf,
                    allow_generic_resume=not resume_assigned,
                    account_email_override=account_email_override,
                    has_phone_country_code=has_phone_country_code,
                )
                if direct is not None:
                    locked_selectors.add(field.selector)
                    if field.field_type == "file" and resume_pdf is not None and direct.value == str(resume_pdf):
                        resume_assigned = True
                    answers.append(direct)
                else:
                    custom_fields.append(field)

            # Run Tier-2 batched LLM for remaining custom fields (chunked <= 12 sequentially), then apply all answers.
            if custom_fields:
                allowed_custom = [f for f in custom_fields if f.field_type != "file"]
                if allowed_custom:
                    if candidate_ctx is None or job_ctx is None:
                        candidate_ctx, job_ctx = _build_form_context(candidate, job)
                    for start in range(0, len(allowed_custom), MAX_CUSTOM_FIELDS_PER_CALL):
                        chunk = allowed_custom[start : start + MAX_CUSTOM_FIELDS_PER_CALL]
                        prompt = FORM_FILL_PROMPT.format(
                            candidate_context=candidate_ctx,
                            job_context=job_ctx,
                                fields_json=json.dumps([f.model_dump() for f in chunk], ensure_ascii=False),
                        )
                        raw_plan = await llm.invoke(prompt, FormFillPlan, model_env="MODEL_FORM", num_predict=1024)
                        reconciled = raw_plan.reconcile_with_fields(
                                chunk,
                            locked_selectors=frozenset(locked_selectors),
                        )
                        if reconciled.blocks_application_eligibility:
                            summary = reconciled.eligibility_summary or "Application eligibility blocker detected"
                            _append_unique(eligibility_blockers, summary)
                        answers.extend(reconciled.answers)

            filled_this_pass = False
            for answer in answers:
                field = field_by_selector.get(answer.selector)
                if field is None:
                    continue
                if answer.blocks_eligibility:
                    _append_unique(eligibility_blockers, answer.reason or field.label or field.selector)
                    _append_unique(step_unanswered, field.label or field.selector)
                    continue
                fill_value = (
                    None if (answer.needs_human or answer.value is None) else _coerce_answer_value(field, answer.value)
                )
                if fill_value is None:
                    if answer.needs_human or field.required or _is_unanswered_radio(field):
                        _append_unique(step_unanswered, field.label or field.selector)
                    continue

                try:
                    if field.field_type == "file":
                        await browser.upload(field.selector, str(fill_value))
                        if resume_pdf is not None and str(fill_value) == str(resume_pdf):
                            uploaded_resume_on_step = True
                    else:
                        await browser.fill(field.selector, fill_value)
                    answered_selectors.add(field.selector)
                    any_interacted = True
                    filled_this_pass = True
                except Exception:
                    _append_unique(step_unanswered, field.label or field.selector)

            for field in fields:
                if (field.required or _is_unanswered_radio(field)) and field.selector not in answered_selectors:
                    _append_unique(step_unanswered, field.label or field.selector)

            if pending_prompts:
                for item in step_unanswered:
                    _append_unique(unanswered, item)
                return FormFillOutcome(
                    record=ApplicationRecord(
                        job_url=job.job_url,
                        company=job.company,
                        title=job.title,
                        status="ready",
                        resume_pdf=str(resume_pdf) if resume_pdf is not None else None,
                        cover_letter_pdf=str(cover_letter_pdf) if cover_letter_pdf is not None else None,
                        unanswered_fields=unanswered,
                        eligibility_blockers=eligibility_blockers,
                        validation_errors=validation_errors,
                    ),
                    pending_profile_prompts=pending_prompts,
                    validation_errors=validation_errors,
                )

            if eligibility_blockers or step_unanswered or not filled_this_pass:
                break

        for item in step_unanswered:
            _append_unique(unanswered, item)

        if eligibility_blockers:
            break

        if step + 1 >= MAX_WIZARD_STEPS:
            break

        if await browser.has_final_submit():
            break

        should_advance = (is_file_only_step and uploaded_resume_on_step) or not step_unanswered
        if not should_advance:
            break
        advanced = await browser.advance_step()
        if hasattr(browser, "get_validation_errors"):
            for err in await browser.get_validation_errors():
                cleaned_err = str(err).strip()
                if cleaned_err:
                    _append_unique(validation_errors, cleaned_err)
                    _append_unique(unanswered, cleaned_err)
        if not advanced:
            break

    return FormFillOutcome(
        record=ApplicationRecord(
            job_url=job.job_url,
            company=job.company,
            title=job.title,
            status="ready",
            resume_pdf=str(resume_pdf) if resume_pdf is not None else None,
            cover_letter_pdf=str(cover_letter_pdf) if cover_letter_pdf is not None else None,
            unanswered_fields=unanswered,
            eligibility_blockers=eligibility_blockers,
            validation_errors=validation_errors,
        ),
        validation_errors=validation_errors,
    )


def _needs_retry(outcome: FormFillOutcome) -> bool:
    """A pass needs another attempt when blanks or validation errors remain."""
    return bool(outcome.record.unanswered_fields or outcome.validation_errors)


async def _widen_scope(browser: BrowserFormDriver, candidate: Candidate, attempt: int, policy: RetryPolicy) -> None:
    """Expand repeaters on later passes and advance at most one wizard step, never a Submit CTA."""
    if attempt >= policy.expand_repeaters_from and hasattr(browser, "expand_repeater_section"):
        for kind, target in (("work_experience", len(candidate.experience)), ("education", len(candidate.education))):
            try:
                await browser.expand_repeater_section(kind, target + 1)
            except Exception:
                continue
    if attempt >= policy.advance_step_from and not await browser.has_final_submit():
        try:
            await browser.advance_step()
        except Exception:
            return


async def fill_application_with_retries(
    job: Job,
    candidate: Candidate,
    *,
    browser: BrowserFormDriver,
    llm: LLMClient,
    resume_pdf: Path | str,
    cover_letter_pdf: Path | str | None = None,
    credentials: CredentialStore | None = None,
    email_verifier: VerificationEmailReader | None = None,
    account_email_override: str | None = None,
    skipped_profile_keys: frozenset[ProfileFieldKey] = frozenset(),
    resume_existing_page: bool = False,
    policy: RetryPolicy = DEFAULT_RETRY_POLICY,
    sleeper: Callable[[float], Awaitable[None]] = asyncio.sleep,
    on_attempt: Callable[[int], None] | None = None,
) -> FormFillOutcome:
    """Fill across a bounded escalating ladder; blockers and auth walls abort immediately."""
    outcome: FormFillOutcome | None = None
    attempt = 0
    for attempt in range(1, policy.max_attempts + 1):
        if on_attempt is not None:
            on_attempt(attempt)
        if attempt > 1:
            await sleeper(policy.backoff_ms[attempt - 1] / 1000.0)
            await _widen_scope(browser, candidate, attempt, policy)
        outcome = await fill_application_outcome(
            job,
            candidate,
            browser=browser,
            llm=llm,
            resume_pdf=resume_pdf,
            cover_letter_pdf=cover_letter_pdf,
            credentials=credentials,
            email_verifier=email_verifier,
            account_email_override=account_email_override,
            skipped_profile_keys=skipped_profile_keys,
            resume_existing_page=resume_existing_page if attempt == 1 else True,
            resume_current_page=attempt > 1,
        )
        blocked = await browser.detect_blocker()
        auth_wall = await browser.detect_auth_screen()
        if (blocked and policy.abort_on_blocker) or (auth_wall and policy.abort_on_auth_screen):
            return outcome.model_copy(update={"attempts": attempt, "retry_exhausted": False})
        if outcome.pending_profile_prompts or not _needs_retry(outcome):
            return outcome.model_copy(update={"attempts": attempt, "retry_exhausted": False})
        if await browser.has_final_submit():
            return outcome.model_copy(update={"attempts": attempt, "retry_exhausted": True})

    assert outcome is not None
    exhausted = _needs_retry(outcome)
    return outcome.model_copy(update={"attempts": attempt, "retry_exhausted": exhausted})


async def fill_application(
    job: Job,
    candidate: Candidate,
    *,
    browser: BrowserFormDriver,
    llm: LLMClient,
    resume_pdf: Path | str | None = None,
    cover_letter_pdf: Path | str | None = None,
    credentials: CredentialStore | None = None,
    email_verifier: VerificationEmailReader | None = None,
    account_email_override: str | None = None,
    skipped_profile_keys: frozenset[ProfileFieldKey] = frozenset(),
    resume_existing_page: bool = False,
    resume_current_page: bool = False,
) -> ApplicationRecord:
    """Open or resume an application page, fill verified fields, and return the resulting ApplicationRecord."""
    outcome = await fill_application_outcome(
        job,
        candidate,
        browser=browser,
        llm=llm,
        resume_pdf=resume_pdf,
        cover_letter_pdf=cover_letter_pdf,
        credentials=credentials,
        email_verifier=email_verifier,
        account_email_override=account_email_override,
        skipped_profile_keys=skipped_profile_keys,
        resume_existing_page=resume_existing_page,
        resume_current_page=resume_current_page,
    )
    return outcome.record
