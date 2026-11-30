"""Offline unit tests for shared secret redaction and root logging configuration."""

from __future__ import annotations

import ast
import logging
from pathlib import Path

from presentation.redaction import (
    _SECRET_PATTERNS,
    SecretRedactionFilter,
    configure_logging,
    redact_secrets,
)


def test_redact_secrets_masks_tokens_passwords_and_extra_secrets() -> None:
    sample = (
        "icloud=abcd-efgh-ijkl-mnop "
        "access=ya29.a0AfH6SMC_token "
        "refresh=1//04refresh_tok "
        "client=GOCSPX-secret_val "
        "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload "
        '{"password": "hunter2-secret", "api_key": "sk-live-1234"} '
        "custom=my-extra-pass"
    )
    masked = redact_secrets(sample, extra_secrets=("my-extra-pass", "abc"))
    for leaked in (
        "abcd-efgh-ijkl-mnop",
        "ya29.a0AfH6SMC_token",
        "1//04refresh_tok",
        "GOCSPX-secret_val",
        "eyJhbGciOiJIUzI1NiJ9",
        "hunter2-secret",
        "sk-live-1234",
        "my-extra-pass",
    ):
        assert leaked not in masked
    assert "[REDACTED]" in masked
    assert len(_SECRET_PATTERNS) >= 6


def test_secret_redaction_filter_masks_message_args_and_traceback() -> None:
    redactor = SecretRedactionFilter()
    redactor.register_secret("top-secret-phrase")

    record = logging.LogRecord(
        name="test.redaction",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="Failed with password=%s and %s",
        args=("hunter2-val", "top-secret-phrase"),
        exc_info=None,
    )
    assert redactor.filter(record) is True
    assert "hunter2-val" not in str(record.msg)
    assert "top-secret-phrase" not in str(record.msg)
    assert record.args is None

    try:
        raise RuntimeError("Bearer secret-bearer-token-999")
    except RuntimeError:
        import sys

        exc_record = logging.LogRecord(
            name="test.redaction",
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg="Unhandled error",
            args=(),
            exc_info=sys.exc_info(),
        )
    assert redactor.filter(exc_record) is True
    assert exc_record.exc_text is not None
    assert "secret-bearer-token-999" not in exc_record.exc_text
    assert "[REDACTED]" in exc_record.exc_text


def test_configure_logging_attaches_filter_idempotently() -> None:
    root = logging.getLogger()
    prior_filters = list(root.filters)
    prior_handlers = list(root.handlers)
    prior_level = root.level
    try:
        first = configure_logging(logging.WARNING)
        second = configure_logging(logging.INFO)
        assert first is second
        assert sum(isinstance(f, SecretRedactionFilter) for f in root.filters) == 1
        assert root.handlers
        for handler in root.handlers:
            assert sum(isinstance(f, SecretRedactionFilter) for f in handler.filters) == 1
    finally:
        root.filters[:] = prior_filters
        root.handlers[:] = prior_handlers
        root.setLevel(prior_level)


def test_redaction_module_has_zero_cli_fastapi_or_playwright_imports() -> None:
    source = (Path(__file__).resolve().parents[1] / "src" / "presentation" / "redaction.py").read_text(
        encoding="utf-8"
    )
    tree = ast.parse(source)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
            imported.add(node.module)
    for forbidden in ("presentation.cli", "fastapi", "starlette", "uvicorn", "playwright"):
        assert forbidden not in imported
