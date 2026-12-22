"""IMAP failures map to a coded error instead of a raw library exception."""

from __future__ import annotations

import imaplib
from typing import Any
from unittest.mock import MagicMock

import pytest

from job_automation.forms.ports import MailNotAuthorized
from job_automation.infrastructure.mail.imap import ImapMail
from job_automation.infrastructure.secrets.credentials import KeyringStore
from job_automation.shared.errors import DomainError


def _mail(monkeypatch: pytest.MonkeyPatch, failing: str = "", exc: BaseException | None = None,
          host: str = "imap.example.test") -> tuple[ImapMail, list[float]]:
    """An IMAP box whose ``failing`` call raises ``exc``, and the timeouts it was opened with."""
    timeouts: list[float] = []

    def factory(_: str, *, timeout: float) -> Any:
        timeouts.append(timeout)
        box = MagicMock()
        box.__enter__.return_value = box
        box.search.return_value = "OK", [b""]
        if failing:
            getattr(box, failing).side_effect = exc
        return box

    monkeypatch.setattr(imaplib, "IMAP4_SSL", factory)
    return ImapMail(host, "user@example.test", KeyringStore.__new__(KeyringStore)), timeouts


@pytest.mark.parametrize(("failing", "exc", "kind", "auth"), [
    ("login", TimeoutError(), "mail:unavailable:timeout", False),
    ("login", imaplib.IMAP4.abort("x"), "mail:unavailable:abort", False),
    ("login", imaplib.IMAP4.error("bad"), "mail:login_failed", True),
    ("select", imaplib.IMAP4.error("bad"), "mail:unavailable:protocol", False),
    ("login", OSError("down"), "mail:unavailable:network", False),
])  # fmt: skip
def test_imap_timeout_and_errors_mapped(
    monkeypatch: pytest.MonkeyPatch, failing: str, exc: BaseException, kind: str, auth: bool
) -> None:
    mail, timeouts = _mail(monkeypatch, failing, exc)
    with pytest.raises(MailNotAuthorized if auth else DomainError) as caught:
        mail._fetch("jobs.example.com", "verification", "pw")
    assert kind in str(caught.value) and timeouts == [20] and caught.value.__cause__ is not None


def test_imap_empty_host(monkeypatch: pytest.MonkeyPatch) -> None:
    mail, _ = _mail(monkeypatch, host="")
    with pytest.raises(MailNotAuthorized, match="mail:host_missing"):
        mail._fetch("jobs.example.com", "verification", "pw")
