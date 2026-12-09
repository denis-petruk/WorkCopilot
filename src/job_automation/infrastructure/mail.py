"""Mailbox access over IMAP for the current site's verification or recovery message only."""

from __future__ import annotations

import asyncio
import email
import imaplib
import re
from email.message import Message

from job_automation.forms.account import MailNotAuthorized, Purpose
from job_automation.infrastructure.credentials import KeyringStore
from job_automation.infrastructure.jobspy_adapter import _plain_text

_WORDS = {"verification": r"verif|confirm|code", "recovery": r"reset|recover|password"}
_CODE = re.compile(r"\b(\d{6,8})\b")
_LINK = re.compile(r"https://[^\s<>\"']+")
_HREF = re.compile(r"<a\b[^>]*?href=[\"']([^\"']+)[\"'][^>]*>", re.IGNORECASE)
_SECOND_LEVEL = {"co", "com", "org", "net", "ac", "gov", "edu"}  # jobs.company.co.uk -> company.co.uk


def extract(text: str, purpose: Purpose) -> str | None:
    """A numeric code for verification; a link for recovery (or a code when the site sends one)."""
    if purpose == "recovery" and (link := _LINK.search(text)):
        return link.group(0)
    code = _CODE.search(text)
    return code.group(1) if code else None


def _body(message: Message) -> str:
    """Plain text when present, else the HTML part as text with each link's address kept."""
    parts = {p.get_content_type(): p.get_payload(decode=True) for p in reversed(list(message.walk()))}
    for kind in ("text/plain", "text/html"):
        if isinstance(raw := parts.get(kind), bytes):
            text = raw.decode("utf-8", "replace")
            return text if kind == "text/plain" else _plain_text(_HREF.sub(r" \1 ", text))
    return ""


def _domain(site: str) -> str:
    labels = site.split(".")
    keep = 3 if len(labels) > 2 and len(labels[-1]) == 2 and labels[-2] in _SECOND_LEVEL else 2
    return ".".join(labels[-keep:])


class ImapMail:
    """Gmail or iCloud with an app password kept in the Keychain; first use raises ``MailNotAuthorized``."""

    def __init__(self, host: str, user: str, keys: KeyringStore) -> None:
        self.host, self.user, self.keys = host, user, keys

    def _fetch(self, site: str, purpose: Purpose, password: str) -> str | None:
        domain = _domain(site)
        with imaplib.IMAP4_SSL(self.host) as box:
            box.login(self.user, password)
            box.select("INBOX", readonly=True)
            _, found = box.search(None, "FROM", f'"{domain}"')
            for number in reversed(found[0].split()[-5:]):
                _, data = box.fetch(number, "(RFC822)")
                raw = data[0][1] if data and isinstance(data[0], tuple) else b""
                message = email.message_from_bytes(raw if isinstance(raw, bytes) else b"")
                if re.search(_WORDS[purpose], str(message["Subject"] or ""), re.IGNORECASE) and (
                    value := extract(_body(message), purpose)
                ):
                    return value
        return None

    async def message(self, site: str, purpose: Purpose) -> str | None:
        password = self.keys.get(f"job-automation:mail:{self.user}")
        if password is None:
            raise MailNotAuthorized
        return await asyncio.to_thread(self._fetch, site, purpose, password)
