"""Page contracts and CAPTCHA detection. The page is data: only Python reads it and decides."""

from __future__ import annotations

from typing import Literal

from job_automation.jobs.domain.models import DomainModel

FieldKind = Literal["text", "textarea", "select", "checkbox", "file"]
_CHALLENGE_HOSTS = ("google.com/recaptcha", "recaptcha.net", "hcaptcha.com", "challenges.cloudflare.com", "geetest.com")
_CHALLENGE_MARKERS = ("g-recaptcha", "h-captcha", "cf-turnstile", "cf-challenge", "captcha-challenge", "challenge-form")


class FormField(DomainModel):
    id: str
    label: str
    kind: FieldKind = "text"
    required: bool = False
    options: tuple[str, ...] = ()
    value: str = ""
    error: bool = False
    message: str = ""


class PageSnapshot(DomainModel):
    """What the live page shows now. ``frames`` are iframe sources, ``markers`` element ids and classes."""

    fields: tuple[FormField, ...] = ()
    frames: tuple[str, ...] = ()
    markers: tuple[str, ...] = ()
    final: bool = False
    auth: bool = False


def detect_challenge(snapshot: PageSnapshot) -> bool:
    """DOM signals only: a known challenge frame or container. Page text that mentions the word is not a signal."""
    frames = (frame.lower() for frame in snapshot.frames)
    if any(host in frame for frame in frames for host in _CHALLENGE_HOSTS):
        return True
    return any(marker in token.lower() for token in snapshot.markers for marker in _CHALLENGE_MARKERS)
