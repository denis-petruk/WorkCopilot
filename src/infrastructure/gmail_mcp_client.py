"""Read-only `@gongrzhe/server-gmail-autoauth-mcp` stdio client implementing VerificationEmailReader."""

from __future__ import annotations

import asyncio
import os
import re
import shlex
import shutil
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, ClassVar

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from domain.application import EmailVerification
from domain.text import extract_verification_details
from infrastructure.icloud_mcp_client import decode_mcp_tool_result, score_verification_message

GMAIL_MCP_PACKAGE = "@gongrzhe/server-gmail-autoauth-mcp"
_KNOWN_HEADERS = frozenset({"thread id", "subject", "from", "to", "date", "id"})
_SINGLE_LINE_HEADER_SPLIT_RE = re.compile(r"\s+/\s+(?=(?:Thread ID|Subject|From|To|Date):)")
_ATTACHMENTS_FOOTER_RE = re.compile(r"(?:\A|\r?\n)Attachments\s*\(\d+\):.*\Z", re.DOTALL)


def resolve_gmail_oauth_path(oauth_path: str | Path | None = None) -> Path:
    """Resolve Google OAuth client keys path with `~` expansion and env fallback."""
    raw = str(oauth_path or os.getenv("GMAIL_OAUTH_PATH") or "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".gmail-mcp" / "gcp-oauth.keys.json"


def resolve_gmail_credentials_path(credentials_path: str | Path | None = None) -> Path:
    """Resolve stored Gmail OAuth token credentials path with `~` expansion and env fallback."""
    raw = str(credentials_path or os.getenv("GMAIL_CREDENTIALS_PATH") or "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".gmail-mcp" / "credentials.json"


def resolve_gmail_mcp_command() -> tuple[str, list[str]]:
    """Locate the `@gongrzhe/server-gmail-autoauth-mcp` stdio launcher."""
    override = (os.getenv("GMAIL_MCP_COMMAND") or "").strip()
    if override:
        parts = shlex.split(override)
        if parts:
            return str(Path(parts[0]).expanduser()), parts[1:]

    local_bin = Path.home() / ".local" / "bin" / "gmail-mcp"
    if local_bin.is_file():
        return str(local_bin), []

    on_path = shutil.which("gmail-mcp")
    if on_path:
        return on_path, []

    npx = shutil.which("npx")
    if npx:
        return npx, ["-y", GMAIL_MCP_PACKAGE]

    raise RuntimeError(
        "Gmail MCP launcher not found. Install Node.js (`npx`) or set `GMAIL_MCP_COMMAND`."
    )


def _strip_attachments_footer(body: str) -> str:
    """Remove trailing `@gongrzhe/server-gmail-autoauth-mcp` `Attachments (N):` metadata block."""
    return _ATTACHMENTS_FOOTER_RE.sub("", body).rstrip()


def parse_gmail_search_results(payload: Any) -> list[dict[str, str]]:
    """Parse `search_emails` text blocks (`ID: / Subject: / From: / Date:`) into dicts."""
    if isinstance(payload, list):
        if all(isinstance(item, dict) for item in payload):
            out: list[dict[str, str]] = []
            for item in payload:
                msg_id = str(item.get("id") or item.get("ID") or "").strip()
                if not msg_id:
                    continue
                out.append(
                    {
                        "id": msg_id,
                        "subject": str(item.get("subject") or item.get("Subject") or "").strip(),
                        "from": str(item.get("from") or item.get("From") or item.get("sender") or "").strip(),
                        "date": str(item.get("date") or item.get("Date") or "").strip(),
                    }
                )
            return out
        text = "\n\n".join(str(item) for item in payload if item is not None).strip()
    else:
        text = str(payload or "").strip()

    if not text:
        return []

    entries: list[dict[str, str]] = []
    for block in re.split(r"\r?\n\s*\r?\n", text):
        current: dict[str, str] = {}
        for raw_line in block.splitlines():
            key, sep, value = raw_line.partition(":")
            if not sep:
                continue
            key_norm = key.strip().casefold()
            if key_norm == "id" and "id" in current:
                entries.append(current)
                current = {}
            if key_norm in {"id", "subject", "from", "date", "snippet"}:
                current[key_norm] = value.strip()
        if current.get("id"):
            entries.append(current)
    return entries


def parse_gmail_read_result(payload: Any) -> dict[str, str]:
    """Parse `read_email` header/body output and strip any trailing `Attachments (N):` footer."""
    if isinstance(payload, dict):
        return {
            "subject": str(payload.get("subject") or payload.get("Subject") or "").strip(),
            "from": str(payload.get("from") or payload.get("From") or payload.get("sender") or "").strip(),
            "body": _strip_attachments_footer(str(payload.get("body") or "")),
        }

    if isinstance(payload, list):
        text = "\n\n".join(str(item) for item in payload if item is not None)
    else:
        text = str(payload or "")
    if not text.strip():
        return {"subject": "", "from": "", "body": ""}

    parts = re.split(r"\r?\n\s*\r?\n", text.lstrip("\r\n"), maxsplit=1)
    header_block = parts[0]
    header_lines = header_block.splitlines()
    if len(header_lines) == 1 and " / " in header_block:
        header_lines = _SINGLE_LINE_HEADER_SPLIT_RE.split(header_block)

    headers: dict[str, str] = {}
    has_known_header = False
    for line in header_lines:
        key, sep, value = line.partition(":")
        if not sep:
            continue
        key_norm = key.strip().casefold()
        if key_norm in _KNOWN_HEADERS:
            has_known_header = True
            headers[key_norm] = value.strip()

    if not has_known_header:
        return {"subject": "", "from": "", "body": _strip_attachments_footer(text)}

    raw_body = parts[1] if len(parts) > 1 else ""
    return {
        "subject": headers.get("subject", ""),
        "from": headers.get("from", ""),
        "body": _strip_attachments_footer(raw_body),
    }


class GmailMcpVerificationReader:
    """Read-only `@gongrzhe/server-gmail-autoauth-mcp` client extracting ATS email confirmation codes or links."""

    ALLOWED_TOOLS: ClassVar[frozenset[str]] = frozenset({"search_emails", "read_email"})

    def __init__(
        self,
        email: str | None = None,
        oauth_path: str | Path | None = None,
        credentials_path: str | Path | None = None,
        session_factory: Callable[[], AsyncIterator[Any]] | None = None,
    ) -> None:
        self._email = email
        self._oauth_path = oauth_path
        self._credentials_path = credentials_path
        self._session_factory = session_factory

    def provider_name(self) -> str:
        """Return the identifier of this verification email reader."""
        return "gmail-mcp"

    def account_email(self) -> str | None:
        """Return the configured Gmail address, if provided."""
        val = (self._email or "").strip()
        return val or None

    def build_server_params(self) -> StdioServerParameters:
        """Construct stdio MCP launch parameters with expanded OAuth and credentials paths."""
        cmd, args = resolve_gmail_mcp_command()
        env = dict(os.environ)
        env["GMAIL_OAUTH_PATH"] = str(resolve_gmail_oauth_path(self._oauth_path))
        env["GMAIL_CREDENTIALS_PATH"] = str(resolve_gmail_credentials_path(self._credentials_path))
        return StdioServerParameters(command=cmd, args=args, env=env)

    @asynccontextmanager
    async def _open_session(self) -> AsyncIterator[Any]:
        if self._session_factory is not None:
            async with self._session_factory() as session:
                yield session
            return

        params = self.build_server_params()
        async with stdio_client(params) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                yield session

    async def _call_tool(self, session: Any, name: str, arguments: dict[str, Any]) -> Any:
        if name not in self.ALLOWED_TOOLS:
            raise PermissionError(
                f"Blocked non-read-only Gmail MCP tool call: {name!r} "
                f"(allowed: {sorted(self.ALLOWED_TOOLS)})"
            )
        res = await session.call_tool(name, arguments)
        decoded = decode_mcp_tool_result(res, default_error="gmail-mcp tool call failed")
        if isinstance(decoded, str) and decoded.lstrip().startswith("Error: "):
            raise RuntimeError(decoded.strip())
        return decoded

    async def snapshot_inbox_state(self) -> dict[str, Any]:
        """Return `{"after_epoch": int, "seen_ids": [...]}` prior to `Create Account`."""
        after_epoch = max(int(time.time()) - 5, 0)
        async with self._open_session() as session:
            payload = await self._call_tool(
                session,
                "search_emails",
                {"query": "in:inbox", "maxResults": 20},
            )
            msgs = parse_gmail_search_results(payload)
            return {
                "after_epoch": after_epoch,
                "seen_ids": [m["id"] for m in msgs if m.get("id")],
            }

    async def wait_for_verification(
        self,
        *,
        baseline_uids: dict[str, Any] | None = None,
        site_key: str = "",
        company: str = "",
        timeout_seconds: float = 45.0,
        poll_interval: float = 4.0,
    ) -> EmailVerification | None:
        """Poll read-only Gmail MCP tools until a matching confirmation code or URL arrives."""
        baseline = baseline_uids or {}
        raw_after = baseline.get("after_epoch")
        try:
            after_epoch = int(raw_after) if raw_after is not None else None
        except (TypeError, ValueError):
            after_epoch = None
        seen_ids = {str(item) for item in (baseline.get("seen_ids") or []) if item}
        query = f"in:inbox after:{after_epoch}" if after_epoch is not None and after_epoch > 0 else "in:inbox"

        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(timeout_seconds, 0.0)
        unextracted_match: EmailVerification | None = None

        async with self._open_session() as session:
            while True:
                payload = await self._call_tool(
                    session,
                    "search_emails",
                    {"query": query, "maxResults": 20},
                )
                msgs = parse_gmail_search_results(payload)
                fresh = [m for m in msgs if m.get("id") and m["id"] not in seen_ids]
                scored = sorted(
                    (
                        (
                            score_verification_message(m, site_key=site_key, company=company),
                            -idx,
                            m,
                        )
                        for idx, m in enumerate(fresh)
                    ),
                    key=lambda row: (row[0], row[1]),
                    reverse=True,
                )
                for score, _, summary in scored:
                    msg_id = summary.get("id", "")
                    if score < 3 or not msg_id:
                        continue
                    raw_email = await self._call_tool(session, "read_email", {"messageId": msg_id})
                    parsed = parse_gmail_read_result(raw_email)
                    subject = str(parsed.get("subject") or summary.get("subject") or "")
                    sender = str(parsed.get("from") or summary.get("from") or "")
                    body = str(parsed.get("body") or "")
                    code, url = extract_verification_details(subject, body, site_key=site_key)
                    if code or url:
                        return EmailVerification(
                            folder="INBOX",
                            sender=sender,
                            subject=subject,
                            code=code,
                            verification_url=url,
                        )
                    if unextracted_match is None and score >= 6:
                        unextracted_match = EmailVerification(
                            folder="INBOX",
                            sender=sender,
                            subject=subject,
                            raw_note=(
                                f"Verification email '{subject}' from {sender} arrived, "
                                "but gmail-mcp returned no plain-text code or confirmation URL"
                            ),
                        )

                remaining = deadline - loop.time()
                if remaining <= 0:
                    return unextracted_match
                await asyncio.sleep(min(poll_interval, remaining))
