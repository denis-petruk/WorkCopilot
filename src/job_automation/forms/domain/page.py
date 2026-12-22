"""Page contracts and CAPTCHA detection. The page is data: only Python reads it and decides."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Literal
from urllib.parse import parse_qs, urlsplit

from job_automation.jobs.domain.models import DomainModel

FieldKind = Literal["text", "textarea", "select", "radio", "checkbox", "file"]
AuthStepKind = Literal[
    "none",
    "sign_in",
    "register",
    "email_first",
    "code_entry",
    "secondary_mfa",
    "sso_only",
]
AuthControlKind = Literal[
    "email",
    "password",
    "code",
    "submit_sign_in",
    "submit_register",
    "submit_continue",
    "submit_code",
    "switch_sign_in",
    "switch_register",
    "sso",
]

_FENCE_TAG = re.compile(
    r"```|</?(?:untrusted_[^>\s]*|system|assistant|user|instructions|tool_call)[^>]*>",
    re.IGNORECASE,
)
_CHALLENGE_HOSTS = ("google.com/recaptcha", "recaptcha.net", "hcaptcha.com", "challenges.cloudflare.com", "geetest.com")
_CHALLENGE_MARKERS = ("g-recaptcha", "h-captcha", "cf-turnstile", "cf-challenge", "captcha-challenge", "challenge-form")
_SECONDARY_MFA_CUE = re.compile(
    r"\b(2fa|mfa|two[- ]factor|multi[- ]factor|authenticator|totp|sms|text message|"
    r"phone verification|security key|passkey|backup code|recovery code|duo|okta verify|"
    r"approve sign[- ]in|push notification)\b"
)
_EMAIL_CODE_CUE = re.compile(
    r"\b(verification code|login code|one[- ]time code|verify your email|check your email|sent a code)\b"
)
_SSO_ONLY_CUE = re.compile(
    r"\b(sign in with (?:google|microsoft|apple|github|linkedin|okta|sso)|"
    r"continue with (?:google|microsoft|apple|github|linkedin|sso)|single sign[- ]on|sso only)\b"
)
_STRONG_REGISTER_CUE = re.compile(
    r"\b(confirm password|re-enter password|repeat password|already have an account|"
    r"create your account|choose a password|set a password)\b"
)
_STRONG_SIGN_IN_CUE = re.compile(r"\b(don'?t have an account|forgot password|welcome back|need an account)\b")
_REGISTER_CUE = re.compile(r"\b(create (?:an? )?account|register|sign up)\b")
_SIGN_IN_CUE = re.compile(r"\b(sign in|log in|login)\b")


class AuthControl(DomainModel):
    id: str
    kind: AuthControlKind
    label: str
    visible: bool = True


class FormField(DomainModel):
    id: str
    label: str
    kind: FieldKind = "text"
    required: bool = False
    options: tuple[str, ...] = ()
    value: str = ""
    error: bool = False
    message: str = ""
    visible: bool = True
    group: str = ""  # the radio group this option belongs to; one checked member answers the group


class PageSnapshot(DomainModel):
    """What the live page shows now. ``frames`` are iframe sources, ``markers`` element ids and classes."""

    fields: tuple[FormField, ...] = ()
    frames: tuple[str, ...] = ()
    markers: tuple[str, ...] = ()
    final: bool = False
    auth: bool = False
    auth_step: AuthStepKind = "none"
    auth_controls: tuple[AuthControl, ...] = ()
    has_next_button: bool = False
    cookie_banner_survived: bool = False
    url: str = ""
    step_signature: str = ""


def classify_auth_page(
    controls: Sequence[AuthControl],
    cues: Sequence[str] = (),
) -> AuthStepKind:
    """Classify visible auth controls and page cues into one deterministic auth step."""
    visible = [c for c in controls if c.visible]
    kinds = {c.kind for c in visible}
    cue_text = " ".join(cues).casefold()
    combined_text = " ".join([*(c.label for c in visible), *cues]).casefold()

    if _SECONDARY_MFA_CUE.search(combined_text):
        return "secondary_mfa"
    if kinds & {"code", "submit_code"} or (not visible and _EMAIL_CODE_CUE.search(cue_text)):
        return "code_entry"
    if not visible:
        return "sso_only" if _SSO_ONLY_CUE.search(cue_text) else "none"
    if kinds == {"sso"}:
        return "sso_only"
    return _password_step(kinds, cue_text) if "password" in kinds else _passwordless_step(kinds)


def _passwordless_step(kinds: set[AuthControlKind]) -> AuthStepKind:
    both_offered = {"switch_sign_in", "switch_register"} <= kinds or {"submit_sign_in", "submit_register"} <= kinds
    if kinds & {"email", "submit_continue"} or both_offered:
        return "email_first"
    return "register" if "submit_register" in kinds else "sign_in"


def _password_step(kinds: set[AuthControlKind], cue_text: str) -> AuthStepKind:
    """Sign-in or registration: the form's own button decides, then its switch link, then the page text."""
    offers: tuple[tuple[AuthControlKind, AuthControlKind], ...] = (
        ("submit_register", "submit_sign_in"),
        ("switch_sign_in", "switch_register"),
    )
    for registers, signs_in in offers:  # "switch to sign in" sits on the registration form
        if (registers in kinds) != (signs_in in kinds):
            return "register" if registers in kinds else "sign_in"
    if _STRONG_SIGN_IN_CUE.search(cue_text):
        return "sign_in"
    if _STRONG_REGISTER_CUE.search(cue_text):
        return "register"
    if _REGISTER_CUE.search(cue_text) and not _SIGN_IN_CUE.search(cue_text):
        return "register"
    return "sign_in"


def strip_untrusted_fences(text: str) -> str:
    """Remove code fences and prompt-role/untrusted tags so employer text cannot close its own delimiter."""
    return _FENCE_TAG.sub("", text).strip()


def _passive_recaptcha(src: str) -> bool:
    """An invisible reCAPTCHA anchor (Greenhouse loads one on every form) scores in the background.

    It needs no human; if it escalates, a visible ``bframe`` appears and that frame is still a challenge.
    """
    url = urlsplit(src.lower())
    anchor = "/recaptcha/" in url.path and url.path.endswith("/anchor")
    return anchor and parse_qs(url.query).get("size") == ["invisible"]


def detect_challenge(snapshot: PageSnapshot) -> bool:
    """DOM signals only: a known challenge frame or container. Page text that mentions the word is not a signal."""
    frames = (frame.lower() for frame in snapshot.frames if not _passive_recaptcha(frame))
    if any(host in frame for frame in frames for host in _CHALLENGE_HOSTS):
        return True
    return any(marker in token.lower() for token in snapshot.markers for marker in _CHALLENGE_MARKERS)
