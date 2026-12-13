"""Shared error text masking."""

from __future__ import annotations

from job_automation.shared.errors import error_text


def test_error_text_masks_url_and_email() -> None:
    text = error_text(RuntimeError("fail https://jobs.example.test/a?x=1 for me@example.test\nsecond line"))
    assert text == "RuntimeError: fail <url> for <email> second line"
    assert len(error_text(ValueError("x" * 500))) <= 200
