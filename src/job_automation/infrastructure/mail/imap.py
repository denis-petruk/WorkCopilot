"""Mailbox access over IMAP for the current site's verification or recovery message only."""

from __future__ import annotations

import asyncio
import email
import imaplib
import re
from collections.abc import Iterable, Iterator
from email.message import Message

from job_automation.forms.ports import MailNotAuthorized, Purpose
from job_automation.infrastructure.plain_text import plain_text
from job_automation.infrastructure.secrets.credentials import KeyringStore
from job_automation.shared.errors import DomainError

_WORDS: dict[Purpose, str] = {
    "verification": r"verif|confirm|code",
    "login_code": r"login|log[- ]?in|sign[- ]?in|one[- ]?time|passcode|otp|security code|verif|confirm|code",
    "recovery": r"reset|recover|password",
}
_LOGIN_SUBJECT_PRIORITY = re.compile(
    r"login|log[- ]?in|sign[- ]?in|one[- ]?time|passcode|otp|security",
    re.IGNORECASE,
)
_CODE = re.compile(r"\b(\d{6,8})\b")
_LOGIN_ALNUM = re.compile(
    r"\b(?:login\s+code|security\s+code|verification\s+code|one[- ]time\s+code|passcode|otp|code)\b"
    r"[^A-Za-z0-9\n]{0,12}([A-Za-z0-9]{6,10})\b",
    re.IGNORECASE,
)
_LINK = re.compile(r"https://[^\s<>\"']+")
_HREF = re.compile(r"<a\b[^>]*?href=[\"']([^\"']+)[\"'][^>]*>", re.IGNORECASE)
_IMAP_TIMEOUT_S = 20
_SECOND_LEVEL = {"co", "com", "org", "net", "ac", "gov", "edu"}  # jobs.company.co.uk -> company.co.uk


def extract(text: str, purpose: Purpose) -> str | None:
    """A numeric (or labeled login) code for verification/login_code; a link for recovery."""
    if purpose == "recovery" and (link := _LINK.search(text)):
        return link.group(0)
    code = _CODE.search(text)
    if code:
        return code.group(1)
    if purpose == "login_code":
        for match in _LOGIN_ALNUM.finditer(text):
            token = match.group(1)
            if any(ch.isdigit() for ch in token):
                return token
    return None


def html_to_text(raw_html: str) -> str:
    """Convert an HTML message body to plain text while preserving link destinations."""
    return plain_text(_HREF.sub(r" \1 ", raw_html))


def subject_matches_purpose(subject: str, purpose: Purpose) -> bool:
    """Return True when an email subject matches the expected verification/login/recovery purpose."""
    return bool(re.search(_WORDS[purpose], subject, re.IGNORECASE))


def is_primary_login_subject(subject: str) -> bool:
    """Return True when a subject explicitly names a login/sign-in/OTP code rather than generic verification."""
    return bool(_LOGIN_SUBJECT_PRIORITY.search(subject))


def _body(message: Message) -> str:
    """Plain text when present, else the HTML part as text with each link's address kept."""
    parts = {p.get_content_type(): p.get_payload(decode=True) for p in reversed(list(message.walk()))}
    for kind in ("text/plain", "text/html"):
        if isinstance(raw := parts.get(kind), bytes):
            text = raw.decode("utf-8", "replace")
            return text if kind == "text/plain" else html_to_text(text)
    return ""


def site_domain(site: str) -> str:
    """Extract the registrable base domain for site-scoped mail filtering."""
    labels = site.casefold().strip(".").split(".")
    keep = 3 if len(labels) > 2 and len(labels[-1]) == 2 and labels[-2] in _SECOND_LEVEL else 2
    return ".".join(labels[-keep:])


def first_code(messages: Iterable[tuple[str, str]], purpose: Purpose) -> str | None:
    """The code from (subject, body) pairs, newest first. For a login code a subject that names one wins over an
    earlier generic verification message."""
    fallback: str | None = None
    for subject, body in messages:
        if value := extract(body, purpose):
            if purpose != "login_code" or is_primary_login_subject(subject):
                return value
            fallback = fallback or value
    return fallback


def _mail_error(exc: imaplib.IMAP4.error | OSError, *, logged_in: bool) -> Exception:
    """A wrong login is for the human to fix; network and protocol failures stop the run."""
    if isinstance(exc, imaplib.IMAP4.abort):
        return DomainError("mail:unavailable:abort")
    if isinstance(exc, imaplib.IMAP4.error):
        return DomainError("mail:unavailable:protocol") if logged_in else MailNotAuthorized("mail:login_failed")
    return DomainError("mail:unavailable:timeout" if isinstance(exc, TimeoutError) else "mail:unavailable:network")


def _recent(box: imaplib.IMAP4, domain: str, purpose: Purpose) -> Iterator[tuple[str, str]]:
    """(subject, body) of the sender domain's last five messages whose subject fits, newest first."""
    _, found = box.search(None, "FROM", f'"{domain}"')
    for number in reversed(found[0].split()[-5:]):
        _, data = box.fetch(number, "(RFC822)")
        raw = data[0][1] if data and isinstance(data[0], tuple) else b""
        message = email.message_from_bytes(raw if isinstance(raw, bytes) else b"")
        subject = str(message["Subject"] or "")
        if subject_matches_purpose(subject, purpose):
            yield subject, _body(message)


class ImapMail:
    """Gmail or iCloud with an app password kept in the Keychain; first use raises ``MailNotAuthorized``."""

    def __init__(self, host: str, user: str, keys: KeyringStore) -> None:
        self.host, self.user, self.keys = host, user, keys

    def _fetch(self, site: str, purpose: Purpose, password: str) -> str | None:
        if not self.host:
            raise MailNotAuthorized("mail:host_missing")
        domain = site_domain(site)
        logged_in = False
        try:
            with imaplib.IMAP4_SSL(self.host, timeout=_IMAP_TIMEOUT_S) as box:
                box.login(self.user, password)
                logged_in = True
                box.select("INBOX", readonly=True)
                return first_code(_recent(box, domain, purpose), purpose)
        except (imaplib.IMAP4.error, OSError) as exc:
            raise _mail_error(exc, logged_in=logged_in) from exc

    async def message(self, site: str, purpose: Purpose) -> str | None:
        password = self.keys.get(f"job-automation:mail:{self.user}")
        if password is None:
            raise MailNotAuthorized
        return await asyncio.to_thread(self._fetch, site, purpose, password)
