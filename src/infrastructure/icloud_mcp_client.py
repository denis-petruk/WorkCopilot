"""Read-only `icloud-mcp` stdio client implementing application.ports.VerificationEmailReader."""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import shutil
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from domain.application import EmailVerification
from domain.text import extract_verification_details, normalize_text

_EMAIL_VERIFY_KEYWORDS = (
    "verify",
    "verification",
    "confirm",
    "confirmation",
    "activate",
    "passcode",
    "one-time",
    "security code",
    "account created",
    "welcome",
)


def resolve_icloud_mcp_command() -> tuple[str, list[str]]:
    """Locate the `icloud-mcp` stdio launcher without touching `.venv` incompatible `mcp>=2`."""
    override = (os.getenv("ICLOUD_MCP_COMMAND") or "").strip()
    if override:
        parts = shlex.split(override)
        return str(Path(parts[0]).expanduser()), parts[1:]

    pipx_bin = Path.home() / ".local" / "bin" / "icloud-mcp"
    if pipx_bin.is_file():
        return str(pipx_bin), []

    on_path = shutil.which("icloud-mcp")
    if on_path:
        return on_path, []

    uvx = shutil.which("uvx")
    if uvx:
        return uvx, ["--with", "mcp<2", "icloud-mcp"]

    raise RuntimeError(
        "icloud-mcp executable not found. Install via: "
        "`pipx install icloud-mcp && pipx runpip icloud-mcp install 'mcp<2'`"
    )


def decode_mcp_tool_result(res: Any, *, default_error: str = "MCP tool call failed") -> Any:
    """Decode an MCP CallToolResult across `mcp` 1.x/2.x and `fastmcp.Client` payloads."""
    if getattr(res, "is_error", False) or getattr(res, "isError", False):
        texts = [getattr(item, "text", str(item)) for item in (getattr(res, "content", None) or [])]
        raise RuntimeError(" ".join(t for t in texts if t).strip() or default_error)

    structured = getattr(res, "structured_content", None)
    if structured is None:
        structured = getattr(res, "structuredContent", None)
    if structured is not None:
        if isinstance(structured, dict) and set(structured.keys()) == {"result"}:
            return structured["result"]
        return structured

    data = getattr(res, "data", None)
    if data is not None:
        return data

    content = list(getattr(res, "content", None) or [])
    if not content:
        return None
    if len(content) == 1:
        raw = getattr(content[0], "text", None)
        if not raw:
            return None
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return raw

    parsed_items: list[Any] = []
    for item in content:
        raw = getattr(item, "text", None)
        if not raw:
            continue
        try:
            parsed_items.append(json.loads(raw))
        except json.JSONDecodeError:
            parsed_items.append(raw)
    return parsed_items


def _as_dict_list(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, list):
        return []
    out: list[dict[str, Any]] = []
    for item in payload:
        if hasattr(item, "model_dump"):
            out.append(item.model_dump(by_alias=True))
        elif isinstance(item, dict):
            out.append(item)
    return out


def score_verification_message(msg: Mapping[str, Any], *, site_key: str, company: str) -> int:
    """Score an email summary by verification keywords and sender/subject alignment with the ATS target."""
    sender = normalize_text(str(msg.get("from") or msg.get("sender") or ""))
    subject = normalize_text(str(msg.get("subject") or ""))
    snippet = normalize_text(str(msg.get("snippet") or ""))
    combined = f"{sender} {subject} {snippet}"

    score = 0
    if any(kw in subject for kw in _EMAIL_VERIFY_KEYWORDS):
        score += 5
    elif any(kw in combined for kw in _EMAIL_VERIFY_KEYWORDS):
        score += 3

    host = site_key.split("/")[0].casefold()
    tokens: list[str] = []
    if host:
        tokens.extend(part for part in host.split(".") if len(part) >= 4 and part not in {"jobs", "apply", "careers"})
    if company:
        tokens.extend(tok for tok in normalize_text(company).split() if len(tok) >= 4)
    if "workday" in host:
        tokens.append("workday")

    for tok in set(tokens):
        if tok in sender:
            score += 6
        elif tok in combined:
            score += 3

    return score


class ICloudMcpVerificationReader:
    """Read-only `icloud-mcp` client extracting ATS email confirmation codes or links."""

    def __init__(
        self,
        *,
        username: str | None = None,
        keyring_service: str | None = None,
        session_factory: Callable[[], AsyncIterator[Any]] | None = None,
    ) -> None:
        load_dotenv()
        self._username = username
        self._keyring_service = keyring_service
        self._session_factory = session_factory

    def provider_name(self) -> str:
        """Return the identifier of this verification email reader."""
        return "icloud-mcp"

    def account_email(self) -> str | None:
        load_dotenv()
        val = (self._username or os.getenv("ICLOUD_USERNAME") or "").strip()
        return val or None

    def build_server_params(self) -> StdioServerParameters:
        """Construct stdio MCP launch parameters with strict read-only `ICLOUD_ENABLE_WRITES=0`."""
        username = self.account_email()
        if not username:
            raise RuntimeError("ICLOUD_USERNAME is not set in environment or .env")

        cmd, args = resolve_icloud_mcp_command()
        env = dict(os.environ)
        env["ICLOUD_USERNAME"] = username
        keyring_svc = (self._keyring_service or os.getenv("ICLOUD_KEYRING_SERVICE") or "").strip()
        if keyring_svc:
            env["ICLOUD_KEYRING_SERVICE"] = keyring_svc
        # Enforce strict read-only IMAP mode on the server subprocess.
        env["ICLOUD_ENABLE_WRITES"] = "0"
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
        res = await session.call_tool(name, arguments)
        return decode_mcp_tool_result(res, default_error="icloud-mcp tool call failed")

    async def snapshot_inbox_state(self) -> dict[str, Any]:
        """Return `{folder: max_uid}` prior to submitting `Create Account` so only fresh messages match."""
        async with self._open_session() as session:
            msgs = _as_dict_list(
                await self._call_tool(session, "list_mail", {"folder": "INBOX", "limit": 5})
            )
            return {"INBOX": max((int(m.get("uid") or 0) for m in msgs), default=0)}

    async def wait_for_verification(
        self,
        *,
        baseline_uids: dict[str, Any] | None = None,
        site_key: str = "",
        company: str = "",
        timeout_seconds: float = 45.0,
        poll_interval: float = 4.0,
    ) -> EmailVerification | None:
        """Poll read-only `icloud-mcp` mail tools until a matching confirmation code or URL arrives."""
        since_str = (date.today() - timedelta(days=1)).isoformat()
        baseline = baseline_uids or {}
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(timeout_seconds, 0.0)
        unextracted_match: EmailVerification | None = None

        async with self._open_session() as session:
            folder = "INBOX"
            while True:
                msgs = _as_dict_list(
                    await self._call_tool(
                        session,
                        "list_mail",
                        {"folder": folder, "since_date": since_str, "limit": 20},
                    )
                )
                try:
                    min_uid = int(baseline.get(folder) or 0)
                except (TypeError, ValueError):
                    min_uid = 0
                fresh = [m for m in msgs if int(m.get("uid") or 0) > min_uid]
                scored = sorted(
                    (
                        (
                            score_verification_message(m, site_key=site_key, company=company),
                            int(m.get("uid") or 0),
                            m,
                        )
                        for m in fresh
                    ),
                    key=lambda row: (row[0], row[1]),
                    reverse=True,
                )
                for score, uid, summary in scored:
                    if score < 3 or uid <= 0:
                        continue
                    full = await self._call_tool(session, "get_message", {"uid": uid, "folder": folder})
                    if hasattr(full, "model_dump"):
                        full = full.model_dump(by_alias=True)
                    if not isinstance(full, dict):
                        continue
                    subject = str(full.get("subject") or summary.get("subject") or "")
                    sender = str(full.get("from") or full.get("sender") or summary.get("from") or "")
                    body = str(full.get("body") or "")
                    code, url = extract_verification_details(subject, body, site_key=site_key)
                    if code or url:
                        return EmailVerification(
                            uid=uid,
                            folder=folder,
                            sender=sender,
                            subject=subject,
                            code=code,
                            verification_url=url,
                        )
                    if unextracted_match is None and score >= 6:
                        unextracted_match = EmailVerification(
                            uid=uid,
                            folder=folder,
                            sender=sender,
                            subject=subject,
                            raw_note=(
                                f"Verification email '{subject}' from {sender} arrived, "
                                "but icloud-mcp returned no plain-text code or confirmation URL"
                            ),
                        )

                remaining = deadline - loop.time()
                if remaining <= 0:
                    return unextracted_match
                await asyncio.sleep(min(poll_interval, remaining))
