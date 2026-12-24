"""Sanitize one posting text for local use: plain text, no identifiers or local PII, never truncated."""

from __future__ import annotations

from job_automation.candidate.domain.privacy import has_identifier_value, scrub_pii
from job_automation.infrastructure.plain_text import CONTROL_CHARS, plain_text


def sanitize_description(raw: object, *, max_bytes: int) -> str | None:
    """The complete sanitized text, or None when there is none that may be used."""
    if not isinstance(raw, str) or len(raw.encode("utf-8")) > max(max_bytes * 4, 524_288):
        return None
    text = plain_text(raw)
    if not text or has_identifier_value(raw) or has_identifier_value(text):
        return None
    safe = CONTROL_CHARS.sub("", scrub_pii(text)).strip()
    return safe if safe and len(safe.encode("utf-8")) <= max_bytes else None
