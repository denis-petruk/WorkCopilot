"""Sanitize one posting text for local use: plain text, no identifiers or local PII, never truncated."""

from __future__ import annotations

from typing import Literal

from job_automation.candidate.domain.privacy import extract_and_scrub_local_pii, has_identifier_value
from job_automation.infrastructure.plain_text import CONTROL_CHARS, plain_text

DescriptionIssue = Literal["missing", "oversize", "incomplete", "needs_human"]
_MIN_RAW_DESCRIPTION_BYTES = 524_288


def sanitize_description(raw: object, *, max_bytes: int) -> tuple[str | None, DescriptionIssue | None]:
    """Return one complete sanitized description or a typed issue; never truncate."""
    if not isinstance(raw, str) or not raw.strip():
        return None, "missing"
    if len(raw.encode("utf-8")) > max(max_bytes * 4, _MIN_RAW_DESCRIPTION_BYTES):
        return None, "oversize"
    text = plain_text(raw)
    if not text:
        return None, "missing"
    if has_identifier_value(raw) or has_identifier_value(text):  # a mention like "criminal record check" is fine
        return None, "needs_human"
    safe = extract_and_scrub_local_pii(text).llm_safe_text
    safe = CONTROL_CHARS.sub("", safe).strip()
    if not safe:
        return None, "missing"
    if len(safe.encode("utf-8")) > max_bytes:
        return None, "oversize"
    return safe, None


__all__ = ["DescriptionIssue", "sanitize_description"]
