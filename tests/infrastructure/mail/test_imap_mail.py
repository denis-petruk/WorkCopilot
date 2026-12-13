"""IMAP mail reading."""

from __future__ import annotations

import email.message
import imaplib
from typing import Any

import pytest

from job_automation.infrastructure.mail import imap as mail
from job_automation.infrastructure.secrets.credentials import KeyringStore


def _mail(subject: str, *, plain: str = "", html: str = "") -> bytes:
    message = email.message.EmailMessage()
    message["Subject"] = subject
    if plain:
        message.set_content(plain)
    if html:
        message.add_alternative(html, subtype="html") if plain else message.set_content(html, subtype="html")
    return message.as_bytes()


class _Box:
    searched: list[str] = []

    def __init__(self, _: str, **__: Any) -> None:
        self.messages = [_mail("Verify your email", html="<p>Your code is <b>654321</b></p>"),
                         _mail("Verify your account", plain="Thanks for signing up.")]  # fmt: skip

    def __enter__(self) -> _Box:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def login(self, *_: str) -> None:
        return None

    def select(self, *_: Any, **__: Any) -> None:
        return None

    def search(self, *criteria: Any) -> tuple[str, list[bytes]]:
        self.searched.append(criteria[-1])
        return "OK", [b"1 2"]

    def fetch(self, number: bytes, _: str) -> tuple[str, list[tuple[bytes, bytes]]]:
        return "OK", [(b"x", self.messages[int(number) - 1])]


def test_imap_reads_html_keeps_registrable_domain_and_skips_codeless_mail(monkeypatch: pytest.MonkeyPatch) -> None:
    """S09-07"""
    monkeypatch.setattr(imaplib, "IMAP4_SSL", _Box)
    found = mail.ImapMail("imap.example.test", "mina", KeyringStore())._fetch(
        "jobs.company.co.uk", "verification", "app-password"
    )
    assert found == "654321" and _Box.searched[-1] == '"company.co.uk"'
    link = '<a href="https://jobs.company.co.uk/reset?t=abc">Reset</a>'
    assert mail.extract(mail._body(email.message_from_bytes(_mail("Reset", html=link))), "recovery") == (
        "https://jobs.company.co.uk/reset?t=abc"
    )
