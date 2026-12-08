"""Mailbox access over IMAP for the current site's verification or recovery message only."""

from __future__ import annotations

import asyncio
import email
import imaplib
import re
from email.message import Message

from job_automation.forms.account import MailNotAuthorized, Purpose
from job_automation.infrastructure.credentials import KeyringStore

_WORDS = {"verification": r"verif|confirm|code", "recovery": r"reset|recover|password"}
_CODE = re.compile(r"\b(\d{6,8})\b")
_LINK = re.compile(r"https://[^\s<>\"']+")


def extract(text: str, purpose: Purpose) -> str | None:
    """A numeric code for verification; a link for recovery (or a code when the site sends one)."""
    if purpose == "recovery" and (link := _LINK.search(text)):
        return link.group(0)
    code = _CODE.search(text)
    return code.group(1) if code else None


def _body(message: Message) -> str:
    part = message.get_payload(decode=True) if not message.is_multipart() else next(
        (p.get_payload(decode=True) for p in message.walk() if p.get_content_type() == "text/plain"), b""
    )
    return (part or b"").decode("utf-8", "replace") if isinstance(part, bytes | None) else ""


class ImapMail:
    """Gmail or iCloud with an app password kept in the Keychain; first use raises ``MailNotAuthorized``."""

    def __init__(self, host: str, user: str, keys: KeyringStore) -> None:
        self.host, self.user, self.keys = host, user, keys

    def _fetch(self, site: str, purpose: Purpose, password: str) -> str | None:
        domain = ".".join(site.split(".")[-2:])
        with imaplib.IMAP4_SSL(self.host) as box:
            box.login(self.user, password)
            box.select("INBOX", readonly=True)
            _, found = box.search(None, "FROM", f'"{domain}"')
            for number in reversed(found[0].split()[-5:]):
                _, data = box.fetch(number, "(RFC822)")
                raw = data[0][1] if data and isinstance(data[0], tuple) else b""
                message = email.message_from_bytes(raw if isinstance(raw, bytes) else b"")
                if re.search(_WORDS[purpose], str(message["Subject"] or ""), re.IGNORECASE):
                    return extract(_body(message), purpose)
        return None

    async def message(self, site: str, purpose: Purpose) -> str | None:
        password = self.keys.get(f"job-automation:mail:{self.user}")
        if password is None:
            raise MailNotAuthorized
        return await asyncio.to_thread(self._fetch, site, purpose, password)
