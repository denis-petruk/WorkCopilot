"""IMAP failures map to a coded error instead of a raw library exception."""

from __future__ import annotations

import imaplib
from collections.abc import Callable
from typing import Any

import pytest

from job_automation.forms.ports import MailNotAuthorized
from job_automation.infrastructure.mail.imap import ImapMail
from job_automation.infrastructure.secrets.credentials import KeyringStore
from job_automation.shared.errors import DomainError


class _Box:
    def __init__(
        self, host: str, *, timeout: float, on_login: Callable[[], None], on_select: Callable[[], None]
    ) -> None:
        self.timeout = timeout
        self._login, self._select = on_login, on_select

    def __enter__(self) -> _Box:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def login(self, user: str, password: str) -> None:
        self._login()

    def select(self, *args: Any, **kwargs: Any) -> None:
        self._select()

    def search(self, *args: Any) -> tuple[str, list[bytes]]:
        return "OK", [b""]


def _mail(monkeypatch: pytest.MonkeyPatch, *, login: Callable[[], None] = lambda: None,
          select: Callable[[], None] = lambda: None, host: str = "imap.example.test") -> ImapMail:
    seen: list[float] = []

    def factory(h: str, **kwargs: Any) -> _Box:
        seen.append(kwargs["timeout"])
        return _Box(h, timeout=kwargs["timeout"], on_login=login, on_select=select)

    monkeypatch.setattr(imaplib, "IMAP4_SSL", factory)
    box = ImapMail(host, "user@example.test", KeyringStore.__new__(KeyringStore))
    box.timeouts = seen  # type: ignore[attr-defined]
    return box


def _raise(exc: BaseException) -> Callable[[], None]:
    def go() -> None:
        raise exc

    return go


@pytest.mark.parametrize(
    ("login", "select", "kind", "auth"),
    [
        (_raise(TimeoutError()), None, "mail:unavailable:timeout", False),
        (_raise(imaplib.IMAP4.abort("x")), None, "mail:unavailable:abort", False),
        (_raise(imaplib.IMAP4.error("bad")), None, "mail:login_failed", True),
        (None, _raise(imaplib.IMAP4.error("bad")), "mail:unavailable:protocol", False),
        (_raise(OSError("down")), None, "mail:unavailable:network", False),
    ],
)
def test_imap_timeout_and_errors_mapped(
    monkeypatch: pytest.MonkeyPatch, login: Callable[[], None] | None, select: Callable[[], None] | None,
    kind: str, auth: bool,
) -> None:
    mail = _mail(monkeypatch, login=login or (lambda: None), select=select or (lambda: None))
    with pytest.raises(MailNotAuthorized if auth else DomainError) as caught:
        mail._fetch("jobs.example.com", "verification", "pw")
    assert kind in str(caught.value)
    assert not auth or isinstance(caught.value, MailNotAuthorized)
    assert mail.timeouts == [20]  # type: ignore[attr-defined]
    assert caught.value.__cause__ is not None


def test_imap_empty_host(monkeypatch: pytest.MonkeyPatch) -> None:
    mail = _mail(monkeypatch, host="")
    with pytest.raises(MailNotAuthorized, match="mail:host_missing"):
        mail._fetch("jobs.example.com", "verification", "pw")
