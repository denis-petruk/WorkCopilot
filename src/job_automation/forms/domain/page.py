"""Page contracts, CAPTCHA and sign-in detection. The page is data: only Python reads it and decides."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Literal
from urllib.parse import parse_qs, urlsplit

from job_automation.jobs.domain.models import DomainModel

FieldKind = Literal["text", "textarea", "select", "radio", "checkbox", "file"]
_FENCE_TAG = re.compile(
    r"```|</?(?:untrusted_[^>\s]*|system|assistant|user|instructions|tool_call)[^>]*>",
    re.IGNORECASE,
)
_CHALLENGE_HOSTS = ("google.com/recaptcha", "recaptcha.net", "hcaptcha.com", "challenges.cloudflare.com", "geetest.com")
_CHALLENGE_MARKERS = ("g-recaptcha", "h-captcha", "cf-turnstile", "cf-challenge", "captcha-challenge", "challenge-form")
# Wording that marks a sign-in page even when it offers no control the snapshot recognised.
_SIGN_IN_WORDING = re.compile(
    r"\b(2fa|mfa|two[- ]factor|multi[- ]factor|authenticator|totp|sms|text message|"
    r"phone verification|security key|passkey|backup code|recovery code|duo|okta verify|"
    r"approve sign[- ]in|push notification|"
    r"verification code|login code|one[- ]time code|verify your email|check your email|sent a code|"
    r"sign in with (?:google|microsoft|apple|github|linkedin|okta|sso)|"
    r"continue with (?:google|microsoft|apple|github|linkedin|sso)|single sign[- ]on|sso only)\b"
)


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
    auth: bool = False  # a sign-in page
    has_next_button: bool = False
    cookie_banner_survived: bool = False
    url: str = ""
    step_signature: str = ""


def has_sign_in_wording(cues: Sequence[str]) -> bool:
    """True when the page's headings or text speak of signing in with a code, a second factor or SSO."""
    return _SIGN_IN_WORDING.search(" ".join(cues).casefold()) is not None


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
