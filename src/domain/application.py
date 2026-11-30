"""Domain models for ATS form inspection, filling plans, and application tracking."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    from domain.candidate import Candidate
    from domain.job import Job

FieldType = Literal["text", "textarea", "select", "radio", "checkbox", "file", "date"]
ApplicationStatus = Literal["discovered", "tailored", "ready", "applied", "skipped", "failed"]
AuthScreen = Literal["sign_in", "create_account", "email_verification"]
EmailProvider = Literal["gmail", "icloud", "unsupported"]
ProfileFieldKey = Literal[
    "work_authorization_ca",
    "work_authorization_us",
    "gender",
    "race_ethnicity",
    "veteran_status",
    "disability_status",
    "visual_minority",
    "indigenous_status",
    "desired_compensation",
]


class FormField(BaseModel):
    """Single visible input control extracted from an ATS application page."""

    selector: str = Field(min_length=1, description="Unique CSS selector targeting this form control.")
    label: str = Field(default="", description="Human-readable label, aria-label, or placeholder.")
    field_type: FieldType
    options: list[str] = Field(default_factory=list, description="Available choices for select/radio inputs.")
    required: bool = False
    placeholder: str = Field(default="", description="Input placeholder text, if any.")
    current_value: str = Field(default="", description="Current populated value on the page, if any.")
    section: str = Field(
        default="",
        description="Repeatable section tag such as 'work_experience_0' or 'education_0', or '' if top-level.",
    )
    frame_selector: str = Field(
        default="",
        description="Child iframe selector when extracted from a nested frame, or '' for the main document.",
    )
    is_multi_select: bool = Field(
        default=False,
        description="True for multi-select chip/tag inputs accepting multiple values.",
    )


class FieldAnswer(BaseModel):
    """Planned value for a single FormField, or a flag pausing for human input."""

    selector: str = Field(min_length=1)
    value: str | bool | list[str] | None = None
    needs_human: bool = False
    blocks_eligibility: bool = False
    reason: str = ""


class FormFillPlan(BaseModel):
    """Batched structured-output plan returned by Ollama for custom screening questions."""

    answers: list[FieldAnswer] = Field(default_factory=list)
    blocks_application_eligibility: bool = False
    eligibility_summary: str = ""

    def reconcile_with_fields(
        self,
        fields: Sequence[FormField],
        *,
        locked_selectors: frozenset[str] = frozenset(),
    ) -> FormFillPlan:
        """Validate LLM-planned answers against DOM fields, options, and locked deterministic selectors."""
        from domain.text import is_placeholder_option, resolve_option_with_fallback

        def _norm_sel(sel: str) -> str:
            return sel.strip().replace("'", '"')

        field_by_exact = {f.selector: f for f in fields}
        field_by_norm = {_norm_sel(f.selector): f for f in fields}
        locked_norm = {_norm_sel(sel) for sel in locked_selectors}

        reconciled: list[FieldAnswer] = []
        seen_selectors: set[str] = set()
        blocker_reasons: list[str] = []

        for ans in self.answers:
            field = field_by_exact.get(ans.selector) or field_by_norm.get(_norm_sel(ans.selector))
            if field is None:
                continue
            if field.selector in locked_selectors or _norm_sel(field.selector) in locked_norm:
                continue
            if field.selector in seen_selectors:
                continue
            seen_selectors.add(field.selector)

            if ans.blocks_eligibility:
                reason = ans.reason.strip() or f"Eligibility blocker on {field.label or field.selector}"
                blocker_reasons.append(reason)
                reconciled.append(
                    FieldAnswer(
                        selector=field.selector,
                        value=None,
                        needs_human=True,
                        blocks_eligibility=True,
                        reason=reason,
                    )
                )
                continue

            if ans.needs_human or ans.value is None:
                reconciled.append(
                    FieldAnswer(
                        selector=field.selector,
                        value=None,
                        needs_human=ans.needs_human,
                        blocks_eligibility=False,
                        reason=ans.reason,
                    )
                )
                continue

            val: str | bool | list[str] | None = ans.value
            if field.field_type == "checkbox":
                if isinstance(val, str):
                    lowered = val.strip().casefold()
                    if lowered in {"yes", "true", "1", "checked"}:
                        val = True
                    elif lowered in {"no", "false", "0", "unchecked"}:
                        val = False
                    else:
                        val = None
                reconciled.append(
                    FieldAnswer(
                        selector=field.selector,
                        value=val,
                        needs_human=val is None,
                        reason=ans.reason if val is not None else "Invalid checkbox value",
                    )
                )
                continue

            if isinstance(val, bool):
                val = "Yes" if val else "No"

            if field.field_type in {"radio", "select"}:
                text_val = str(val).strip()
                if not text_val or is_placeholder_option(text_val):
                    reconciled.append(
                        FieldAnswer(
                            selector=field.selector,
                            value=None,
                            needs_human=True,
                            reason="Placeholder or empty option rejected",
                        )
                    )
                    continue
                if field.options:
                    matched = resolve_option_with_fallback(
                        field.options,
                        [text_val],
                        allow_not_listed_fallback=False,
                    )
                    if matched is None:
                        reconciled.append(
                            FieldAnswer(
                                selector=field.selector,
                                value=None,
                                needs_human=True,
                                reason=f"Planned option '{text_val}' not present in field options",
                            )
                        )
                        continue
                    val = matched
                else:
                    val = text_val
            else:
                text_val = str(val).strip()
                if not text_val:
                    reconciled.append(
                        FieldAnswer(
                            selector=field.selector,
                            value=None,
                            needs_human=True,
                            reason=ans.reason,
                        )
                    )
                    continue
                val = text_val

            reconciled.append(
                FieldAnswer(
                    selector=field.selector,
                    value=val,
                    needs_human=False,
                    blocks_eligibility=False,
                    reason=ans.reason,
                )
            )

        blocks_app = self.blocks_application_eligibility or bool(blocker_reasons)
        summary = self.eligibility_summary.strip()
        if blocks_app and not summary:
            summary = "; ".join(blocker_reasons) if blocker_reasons else "Application eligibility blocker detected"

        return FormFillPlan(
            answers=reconciled,
            blocks_application_eligibility=blocks_app,
            eligibility_summary=summary,
        )


class ProfileFieldPrompt(BaseModel):
    """Missing candidate profile, work-auth, EEO, or compensation field requiring human input."""

    key: str = Field(min_length=1)
    selector: str = Field(min_length=1)
    label: str = Field(min_length=1)
    field_type: FieldType
    options: list[str] = Field(default_factory=list)
    country_code: Literal["CA", "US"] | None = None


class ApplicationRecord(BaseModel):
    """Persistent status record preventing duplicate applications to the same job."""

    job_url: str = Field(min_length=1)
    company: str = Field(min_length=1)
    title: str = Field(min_length=1)
    status: ApplicationStatus = "discovered"
    location: str = ""
    resume_pdf: str | None = None
    cover_letter_pdf: str | None = None
    unanswered_fields: list[str] = Field(default_factory=list)
    eligibility_blockers: list[str] = Field(default_factory=list)
    validation_errors: list[str] = Field(default_factory=list)
    error_message: str = ""


class FormFillOutcome(BaseModel):
    """Structured outcome of a form-filling pass, including any pending profile prompts."""

    record: ApplicationRecord
    pending_profile_prompts: list[ProfileFieldPrompt] = Field(default_factory=list)
    validation_errors: list[str] = Field(default_factory=list)
    attempts: int = Field(default=1, ge=1, le=3)
    retry_exhausted: bool = False


class RetryPolicy(BaseModel):
    """Frozen bounded retry ladder for a single application form."""

    model_config = ConfigDict(frozen=True)

    max_attempts: int = Field(default=3, ge=1, le=3)
    backoff_ms: tuple[int, int, int] = (0, 400, 900)
    expand_repeaters_from: int = Field(default=2, ge=1)
    advance_step_from: int = Field(default=3, ge=1)
    abort_on_blocker: bool = True
    abort_on_auth_screen: bool = True


class SiteCredential(BaseModel):
    """Stored ATS portal login credentials scoped to a tenant host and candidate email."""

    site_key: str = Field(min_length=1)
    login_url: str = Field(default="")
    email: str = Field(min_length=1)
    password: str = Field(min_length=1)
    source: Literal["llm_signup", "user_browser"] = "llm_signup"
    verified: bool = False
    created_at: str = Field(default="")
    updated_at: str = Field(default="")


class EmailVerification(BaseModel):
    """Parsed verification code or confirmation URL extracted from a read-only email message."""

    uid: int = 0
    folder: str = Field(default="INBOX")
    sender: str = Field(default="")
    subject: str = Field(default="")
    code: str | None = None
    verification_url: str | None = None
    raw_note: str = Field(default="")


class EmailMcpConfig(BaseModel):
    """Non-secret configuration specifying the active email MCP backend and credential pointers."""

    provider: Literal["gmail", "icloud"]
    email: str = Field(min_length=1)
    gmail_oauth_path: str | None = None
    gmail_credentials_path: str | None = None
    icloud_keyring_service: str = "icloud-mcp"


class EmailSetupStatus(BaseModel):
    """Readiness inspection result for automated ATS email confirmation setup."""

    provider: EmailProvider
    email: str = ""
    ready: bool = False
    missing: list[str] = Field(default_factory=list)
    instructions: list[str] = Field(default_factory=list)
    config: EmailMcpConfig | None = None


_HARD_PII_RE = re.compile(
    r"\b(?:ssn|sin|social\s+security|social\s+insurance|date\s+of\s+birth|birth\s*date|"
    r"birth\w*|born|dob|"
    r"passport|driver'?s?\s+licen[cs]e|government\s+id|national\s+id|tax\s+id|"
    r"criminal|convict(?:ion|ed|ions)?|arrest\w*|felony|background\s+check|credit\s+check|"
    r"security\s+clearance|drug\s+test)\b",
    re.IGNORECASE,
)


def is_hard_pii_question(*parts: str) -> bool:
    """Recognize hard-PII and background-check questions across form metadata."""
    return bool(_HARD_PII_RE.search(re.sub(r"[_-]+", " ", " ".join(parts))))
_WORK_AUTH_RE = re.compile(
    r"\b(?:work\s+authori[sz]ation|authori[sz]ed\s+to\s+work|legally\s+entitled|legally\s+eligible|"
    r"eligible\s+to\s+work|right\s+to\s+work|sponsorship|visa\s+status|immigration\s+status|"
    r"work\s+permit|permit\s+status|citizenship|citizen)\b",
    re.IGNORECASE,
)
_SPONSORSHIP_RE = re.compile(r"\bsponsor\w*\b", re.IGNORECASE)
_PERMIT_STATUS_RE = re.compile(r"\b(?:permit|status|citizenship|citizen|resident)\b", re.IGNORECASE)
_COMPENSATION_RE = re.compile(
    r"\b(?:salary|compensation|pay\s+expectation|(?:expected|desired)\s+(?:(?:annual|yearly|hourly|base)\s+)*pay|"
    r"base\s+pay|pay\s+rate|"
    r"hourly\s+rate|wage|remuneration)\b",
    re.IGNORECASE,
)
_DEMOGRAPHIC_PATTERNS: tuple[tuple[ProfileFieldKey, re.Pattern[str]], ...] = (
    ("visual_minority", re.compile(r"\b(?:visible|visual)\s+minorit\w*\b", re.IGNORECASE)),
    (
        "indigenous_status",
        re.compile(r"\b(?:indigenous|aboriginal|first\s+nations|m[eé]tis|inuit)\b", re.IGNORECASE),
    ),
    ("gender", re.compile(r"\b(?:gender|sex|pronouns?)\b", re.IGNORECASE)),
    ("race_ethnicity", re.compile(r"\b(?:race|ethnic\w*|hispanic|latino)\b", re.IGNORECASE)),
    ("veteran_status", re.compile(r"\b(?:veteran|military\s+service|protected\s+veteran)\b", re.IGNORECASE)),
    ("disability_status", re.compile(r"\b(?:disabilit\w*|handicap)\b", re.IGNORECASE)),
)
_GENERIC_EEO_RE = re.compile(r"\b(?:eeo|equal\s+employment|self[- ]identif\w*|demographic)\b", re.IGNORECASE)
_DECLINE_RE = re.compile(r"\b(?:prefer\s+not|decline|do\s+not\s+wish|don't\s+wish|choose\s+not)\b", re.IGNORECASE)
_BACKGROUND_WILLINGNESS_RE = re.compile(
    r"\b(?:willing(?:ness)?\s+to\s+(?:complete|submit|undergo)|consent\s+to\s+(?:a\s+)?background|"
    r"background\s+check\s+(?:consent|authorization|willingness)|authori[sz]e\s+(?:a\s+)?background|"
    r"agree\s+to\s+(?:a\s+)?background)\b",
    re.IGNORECASE,
)
_REFERRAL_RE = re.compile(
    r"\b(?:referr(?:al|ed)|employee\s+referral|relative|family\s+member|friend\s+working)\b", re.IGNORECASE
)
_OBLIGATION_RE = re.compile(
    r"\b(?:non[-\s]?compete|non[-\s]?solicit|restrictive\s+covenant|current\s+obligation|contractual\s+obligation)\b",
    re.IGNORECASE,
)
_DECLINE_SYNONYMS = (
    "Prefer not to say",
    "Decline to self-identify",
    "I do not wish to answer",
    "Choose not to disclose",
    "Prefer not to answer",
    "Decline",
)


def _infer_work_auth_country(label: str, job: Job | None) -> Literal["CA", "US"] | None:
    low = label.casefold()
    ca = bool(re.search(r"\b(?:canada|canadian)\b", low))
    us = bool(re.search(
        r"\b(?:united states|usa)\b|(?<!\w)u\.s\.(?!\w)|"
        r"\b(?:in|within)\s+(?:the\s+)?us\b|\bus\s+(?:work|employment|citizen|visa|job)\b",
        low,
    ))
    if ca and us:
        return None
    if ca:
        return "CA"
    if us:
        return "US"
    if job is not None and job.location and job.location.country_code in {"CA", "US"}:
        return job.location.country_code
    return None


def _yes_no_answer(field: FormField, *, yes: bool, reason: str) -> FieldAnswer:
    """Return a Yes/No answer shaped for the field's control type and options."""
    from domain.text import resolve_option_with_fallback

    if field.field_type == "checkbox":
        return FieldAnswer(selector=field.selector, value=yes, needs_human=False, reason=reason)
    target = "Yes" if yes else "No"
    if field.options:
        matched = resolve_option_with_fallback(field.options, [target], allow_not_listed_fallback=False)
        if matched is None:
            return FieldAnswer(
                selector=field.selector,
                value=None,
                needs_human=True,
                reason=f"No matching '{target}' option for {field.label or field.selector}",
            )
        return FieldAnswer(selector=field.selector, value=matched, needs_human=False, reason=reason)
    return FieldAnswer(selector=field.selector, value=target, needs_human=False, reason=reason)


def _learned_answer(field: FormField, candidate: Candidate) -> FieldAnswer | None:
    """Return a previously stored exact answer for this question, if one exists."""
    from domain.candidate import normalize_question_key
    from domain.text import resolve_option_with_fallback

    for key in (normalize_question_key(field.label), normalize_question_key(field.selector.lstrip("#"))):
        learned = candidate.learned_answers.get(key)
        if learned is None:
            continue
        value = learned.value
        if field.field_type == "checkbox" and isinstance(value, str):
            value = value.casefold() in {"yes", "true", "1", "checked"}
        if field.field_type in {"radio", "select"} and isinstance(value, str) and field.options:
            matched = resolve_option_with_fallback(field.options, [value], allow_not_listed_fallback=False)
            if matched is None:
                return FieldAnswer(
                    selector=field.selector,
                    value=None,
                    needs_human=True,
                    reason=f"Learned answer did not match options for '{learned.label}'",
                )
            value = matched
        return FieldAnswer(selector=field.selector, value=value, needs_human=False, reason="learned_answer")
    return None


def _background_willingness_answer(field: FormField, candidate: Candidate) -> FieldAnswer:
    """Answer background-check willingness from the profile; refuse selects a decline option."""
    from domain.text import resolve_option_with_fallback

    if candidate.background_check_willingness == "refuse":
        if field.field_type == "checkbox":
            return FieldAnswer(
                selector=field.selector, value=False, needs_human=False, reason="profile:background_refuse"
            )
        decline = next((option for option in field.options if _DECLINE_RE.search(option)), None)
        if decline is None:
            return FieldAnswer(
                selector=field.selector,
                value=None,
                needs_human=True,
                reason="No decline option for background-check refusal",
            )
        return FieldAnswer(
            selector=field.selector, value=decline, needs_human=False, reason="profile:background_refuse"
        )
    if field.field_type == "checkbox":
        return FieldAnswer(selector=field.selector, value=True, needs_human=False, reason="profile:background_yes")
    if field.options:
        matched = resolve_option_with_fallback(
            field.options,
            ["Yes", "I agree", "Agree", "Consent", "Authorize"],
            allow_not_listed_fallback=False,
        )
        if matched is None:
            return FieldAnswer(
                selector=field.selector,
                value=None,
                needs_human=True,
                reason="No affirmative option for background-check willingness",
            )
        return FieldAnswer(selector=field.selector, value=matched, needs_human=False, reason="profile:background_yes")
    return FieldAnswer(selector=field.selector, value="Yes", needs_human=False, reason="profile:background_yes")


def resolve_deterministic_field(
    field: FormField,
    candidate: Candidate,
    job: Job | None = None,
    *,
    skipped_keys: frozenset[ProfileFieldKey] = frozenset(),
) -> FieldAnswer | ProfileFieldPrompt | None:
    """Resolve hard-PII, work-auth, EEO, and JD/profile compensation fields deterministically (0 tokens)."""
    from domain.text import match_compensation_bracket, normalize_text, resolve_option_with_fallback

    label = (field.label or "").strip()
    if not label:
        return None

    # 1. Background-check willingness follows the explicit profile preference (never inferred).
    if _BACKGROUND_WILLINGNESS_RE.search(label):
        return _background_willingness_answer(field, candidate)

    # 2. Hard-PII / legal / background check -> always escalate directly to human, never persist or send to LLM.
    if _HARD_PII_RE.search(label):
        return FieldAnswer(
            selector=field.selector,
            value=None,
            needs_human=True,
            reason="Hard-PII or legal/background field requires manual entry",
        )

    # 3. Exact learned answers win over every family policy.
    learned = _learned_answer(field, candidate)
    if learned is not None:
        return learned

    # 4. Work authorization & visa sponsorship.
    if _WORK_AUTH_RE.search(label):
        if re.search(r"\b(?:immigration|work\s+permit|citizenship|citizen|permit\s+status)\b", label, re.I) or (
            re.search(r"\bvisa\b", label, re.I) and not _SPONSORSHIP_RE.search(label)
        ) or re.search(r"\bvisa\s+status\b", label, re.I):
            return FieldAnswer(
                selector=field.selector, needs_human=True, reason="Immigration status requires human review"
            )
        cc = _infer_work_auth_country(label, job)
        if cc is None:
            return FieldAnswer(
                selector=field.selector, needs_human=True, reason="Work authorization country requires human review"
            )
        key: ProfileFieldKey = "work_authorization_ca" if cc == "CA" else "work_authorization_us"
        if key in skipped_keys:
            return FieldAnswer(
                selector=field.selector,
                value=None,
                needs_human=True,
                reason=f"Skipped profile field '{key}'",
            )
        auth = candidate.work_auth_for(cc)
        if _SPONSORSHIP_RE.search(label) and re.search(
            r"\b(?:work\s+authori[sz]ation|authori[sz]ed\s+to\s+work|legally\s+(?:entitled|eligible)|"
            r"eligible\s+to\s+work|right\s+to\s+work)\b",
            label, re.IGNORECASE,
        ):
            return FieldAnswer(
                selector=field.selector, needs_human=True,
                reason="Combined work authorization and sponsorship question requires manual review",
            )
        if _SPONSORSHIP_RE.search(label) and re.search(
            r"\b(?:without|no|not|never|do\s+not|don't)\b", label, re.IGNORECASE,
        ):
            return FieldAnswer(
                selector=field.selector, needs_human=True, reason="Sponsorship polarity requires human review"
            )
        is_sponsorship = bool(_SPONSORSHIP_RE.search(label)) and "authorized to work" not in label.casefold()
        if not is_sponsorship and re.search(
            r"\b(?:not|never|no\s+longer|unable|ineligible|unauthorized|prohibited|cannot|can't)\b", label, re.I
        ):
            return FieldAnswer(
                selector=field.selector, needs_human=True, reason="Negated authorization requires human review"
            )
        sponsorship_value = candidate.sponsorship_for(cc)
        if (is_sponsorship and sponsorship_value is None) or (not is_sponsorship and auth is None):
            return ProfileFieldPrompt(
                key=key,
                selector=field.selector,
                label=label,
                field_type=field.field_type,
                options=list(field.options),
                country_code=cc,
            )

        if is_sponsorship:
            target_bool = sponsorship_value
            targets = ["Yes"] if target_bool else ["No"]
        else:
            assert auth is not None
            target_bool = auth.authorized
            yes_no = "Yes" if target_bool else "No"
            if auth.permit_label and _PERMIT_STATUS_RE.search(label):
                targets = [auth.permit_label, yes_no]
            elif auth.permit_label:
                targets = [yes_no, auth.permit_label]
            else:
                targets = [yes_no]

        if field.field_type == "checkbox":
            return FieldAnswer(selector=field.selector, value=target_bool, needs_human=False)
        if field.options:
            matched = resolve_option_with_fallback(field.options, targets, allow_not_listed_fallback=False)
            if matched is None:
                return FieldAnswer(
                    selector=field.selector,
                    value=None,
                    needs_human=True,
                    reason=f"No matching work authorization option for '{key}'",
                )
            return FieldAnswer(selector=field.selector, value=matched, needs_human=False)
        return FieldAnswer(selector=field.selector, value=targets[0], needs_human=False)

    # 5. EEO / demographic self-identification fields.
    for demo_key, pattern in _DEMOGRAPHIC_PATTERNS:
        if pattern.search(label):
            if demo_key in skipped_keys:
                return FieldAnswer(
                    selector=field.selector,
                    value=None,
                    needs_human=True,
                    reason=f"Skipped profile field '{demo_key}'",
                )
            stored: str | None = getattr(candidate.demographics, demo_key)
            if not stored:
                # Missing EEO answers are not guessed here; the caller applies the form's decline option.
                return None
            targets = [stored]
            if _DECLINE_RE.search(stored):
                targets.extend(_DECLINE_SYNONYMS)
            if field.options:
                matched = resolve_option_with_fallback(field.options, targets, allow_not_listed_fallback=False)
                if matched is None:
                    return FieldAnswer(
                        selector=field.selector,
                        value=None,
                        needs_human=True,
                        reason=f"Stored demographic '{demo_key}' did not match available options",
                    )
                return FieldAnswer(selector=field.selector, value=matched, needs_human=False)
            return FieldAnswer(selector=field.selector, value=stored, needs_human=False)

    if _GENERIC_EEO_RE.search(label):
        return None

    # 6. Referral questions: Yes + name only when the employer is listed, otherwise an audited No.
    if _REFERRAL_RE.search(label):
        company = normalize_text(job.company) if job is not None else ""
        referrer = candidate.referrals.get(company) if company else None
        if field.field_type in {"text", "textarea"}:
            reason = "profile:referral" if referrer else "profile_default:referral"
            return FieldAnswer(selector=field.selector, value=referrer or "N/A", needs_human=False, reason=reason)
        reason = "profile:referral" if referrer else "profile_default:referral"
        return _yes_no_answer(field, yes=bool(referrer), reason=reason)

    # 7. Current-job obligations / non-compete: Yes only when the profile lists one.
    if _OBLIGATION_RE.search(label):
        return _yes_no_answer(
            field,
            yes=bool(candidate.current_obligations),
            reason="profile:obligation" if candidate.current_obligations else "profile_default:obligation",
        )

    # 8. Salary / compensation expectations (JD max first, then candidate desired_compensation).
    if _COMPENSATION_RE.search(label):
        low = label.casefold()
        req_interval: Literal["hourly", "monthly", "yearly"] | None = None
        if any(tok in low for tok in ("hourly", "per hour", "/hr")):
            req_interval = "hourly"
        elif any(tok in low for tok in ("monthly", "per month", "/mo")):
            req_interval = "monthly"
        elif any(tok in low for tok in ("annual", "yearly", "per year", "/yr")):
            req_interval = "yearly"

        amount: float | None = None
        if job is not None and job.compensation is not None:
            amount = job.compensation.max_or_target(req_interval)
        if amount is None and candidate.desired_compensation is not None:
            amount = candidate.desired_compensation.max_or_target(req_interval)

        if amount is None:
            if "desired_compensation" in skipped_keys:
                return FieldAnswer(
                    selector=field.selector,
                    value=None,
                    needs_human=True,
                    reason="Skipped profile field 'desired_compensation'",
                )
            return ProfileFieldPrompt(
                key="desired_compensation",
                selector=field.selector,
                label=label,
                field_type=field.field_type,
                options=list(field.options),
            )

        if field.options:
            bracket = match_compensation_bracket(field.options, amount)
            if bracket is None:
                return FieldAnswer(
                    selector=field.selector,
                    value=None,
                    needs_human=True,
                    reason="Compensation figure did not match any dropdown bracket",
                )
            return FieldAnswer(selector=field.selector, value=bracket, needs_human=False)

        formatted = str(int(round(amount))) if abs(amount - round(amount)) < 1e-6 else f"{amount:.2f}"
        return FieldAnswer(selector=field.selector, value=formatted, needs_human=False)

    return None
