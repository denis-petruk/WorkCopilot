"""Shared secret redaction patterns, logging filter, and root logging setup."""

from __future__ import annotations

import logging
import re
import sys
from collections.abc import Sequence

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Apple / iCloud app-specific passwords (xxxx-xxxx-xxxx-xxxx)
    (re.compile(r"\b[a-zA-Z]{4}-[a-zA-Z]{4}-[a-zA-Z]{4}-[a-zA-Z]{4}\b"), "[REDACTED]"),
    # Google OAuth access tokens, refresh tokens, and client secrets
    (re.compile(r"\bya29\.[A-Za-z0-9._-]+\b"), "[REDACTED]"),
    (re.compile(r"\b1//[A-Za-z0-9._-]+\b"), "[REDACTED]"),
    (re.compile(r"\bGOCSPX-[A-Za-z0-9._-]+\b"), "[REDACTED]"),
    # Authorization: Bearer <token>
    (re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._~+/=-]+"), r"\1[REDACTED]"),
    # Key-value / JSON secret fields (passwords, OAuth tokens, client secrets)
    (
        re.compile(
            r"(?i)((?:password|passwd|pwd|app_password|client_secret|refresh_token|"
            r"access_token|oauth_token|id_token|api_key|secret)\s*[\"']?\s*[:=]\s*[\"']?)([^\s\"',;}\]]+)"
        ),
        r"\1[REDACTED]",
    ),
)


def redact_secrets(text: str, extra_secrets: Sequence[str] = ()) -> str:
    """Mask site passwords, OAuth tokens, and app-specific passwords in log strings."""
    masked = text
    for secret in extra_secrets:
        if secret and len(secret) >= 4:
            masked = masked.replace(secret, "[REDACTED]")
    for pattern, repl in _SECRET_PATTERNS:
        masked = pattern.sub(repl, masked)
    return masked


class SecretRedactionFilter(logging.Filter):
    """Stdlib logging filter that redacts credentials and tokens from all log records."""

    def __init__(self, extra_secrets: Sequence[str] = ()) -> None:
        super().__init__()
        self._extra_secrets: list[str] = [s for s in extra_secrets if s]

    def register_secret(self, secret: str) -> None:
        if secret and secret not in self._extra_secrets:
            self._extra_secrets.append(secret)

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
        except Exception:
            rendered = str(record.msg)
        record.msg = redact_secrets(rendered, self._extra_secrets)
        record.args = None
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = redact_secrets(record.exc_text, self._extra_secrets)
        return True


def configure_logging(level: int = logging.INFO) -> SecretRedactionFilter:
    """Attach `SecretRedactionFilter` to root logging handlers (idempotent)."""
    root = logging.getLogger()
    root.setLevel(level)
    if not root.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
        root.addHandler(handler)

    existing = next((f for f in root.filters if isinstance(f, SecretRedactionFilter)), None)
    redactor = existing or SecretRedactionFilter()
    if existing is None:
        root.addFilter(redactor)
    for handler in root.handlers:
        if not any(isinstance(f, SecretRedactionFilter) for f in handler.filters):
            handler.addFilter(redactor)
    return redactor
