"""Site-scoped MCP mail adapter (stdio JSON-RPC with shell=False or HTTP) and IMAP fallback wrapper."""

from __future__ import annotations

import asyncio
import json
import queue
import re
import subprocess
import threading
import time
from collections.abc import Sequence
from email.utils import parseaddr
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

import httpx

from job_automation.forms.ports import MailNotAuthorized, MailPort, Purpose
from job_automation.infrastructure.mail.imap import (
    extract,
    html_to_text,
    is_primary_login_subject,
    site_domain,
    subject_matches_purpose,
)
from job_automation.shared.errors import DomainError

_SHELL_BINARIES = frozenset({
    "sh", "bash", "zsh", "dash", "ksh", "csh", "tcsh", "fish",
    "cmd", "cmd.exe", "powershell", "powershell.exe", "pwsh",
})
_UNSAFE_CMD_CHARS = re.compile(r"[\s;&|`$<>(){}*?\x00-\x1f\x7f]")
_PROTOCOL_VERSION = "2024-11-05"


class McpMailError(DomainError):
    """MCP mail transport or protocol failure; carries no OTPs or raw email content."""


def validate_mcp_command(command: str, args: Sequence[str]) -> tuple[str, tuple[str, ...]]:
    cmd = command.strip()
    if not cmd or _UNSAFE_CMD_CHARS.search(cmd) or Path(cmd).name.casefold() in _SHELL_BINARIES:
        raise McpMailError("mail:mcp_invalid_command")
    cleaned: list[str] = []
    for arg in args:
        if any(ch in "\x00\n\r" for ch in arg):
            raise McpMailError("mail:mcp_invalid_args")
        cleaned.append(arg)
    return cmd, tuple(cleaned)


def validate_mcp_url(url: str) -> str:
    cleaned = url.strip()
    if not cleaned or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise McpMailError("mail:mcp_invalid_url")
    parsed = urlparse(cleaned)
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.netloc
        or not parsed.hostname
    ):
        raise McpMailError("mail:mcp_invalid_url")
    if parsed.username is not None or parsed.password is not None:
        raise McpMailError("mail:mcp_url_credentials")
    return cleaned


def _sender_host(sender: str) -> str | None:
    _, addr = parseaddr(sender)
    raw = (addr or sender).strip().casefold()
    if "@" in raw:
        raw = raw.rsplit("@", 1)[-1]
    raw = raw.strip("<>[]().,;:\"' ")
    if not raw or any(ch.isspace() for ch in raw):
        return None
    return raw


def _sender_matches_domain(sender: str, target_domain: str) -> bool:
    host = _sender_host(sender)
    if not host or not target_domain:
        return False
    return host == target_domain or host.endswith("." + target_domain) or site_domain(host) == target_domain


def _first_str(mapping: dict[str, Any], *keys: str) -> str:
    for key in keys:
        val = mapping.get(key)
        if isinstance(val, str) and val.strip():
            return val
    headers = mapping.get("headers")
    if isinstance(headers, dict):
        for key in keys:
            val = headers.get(key)
            if isinstance(val, str) and val.strip():
                return val
    return ""


def _extract_messages(result: Any) -> list[dict[str, Any]]:
    """Normalize MCP tools/call responses into candidate message dicts."""
    if not isinstance(result, dict):
        return []
    candidates: list[Any] = []
    if "structuredContent" in result:
        candidates.append(result["structuredContent"])
    for block in result.get("content", ()) if isinstance(result.get("content"), list) else ():
        if isinstance(block, dict) and isinstance(block.get("text"), str):
            try:
                candidates.append(json.loads(block["text"]))
            except ValueError:
                continue
    candidates.append(result)

    messages: list[dict[str, Any]] = []
    for item in candidates:
        if isinstance(item, list):
            messages.extend(elem for elem in item if isinstance(elem, dict))
        elif isinstance(item, dict):
            for key in ("messages", "items", "results", "emails"):
                seq = item.get(key)
                if isinstance(seq, list):
                    messages.extend(elem for elem in seq if isinstance(elem, dict))
            if any(k in item for k in ("from", "sender", "from_address", "from_email")) and any(
                k in item for k in ("body", "text", "snippet", "plain_text", "html", "subject")
            ):
                messages.append(item)
    return messages


def _select_site_code(result: Any, site: str, purpose: Purpose) -> str | None:
    target_domain = site_domain(site)
    fallback_code: str | None = None
    for msg in _extract_messages(result):
        sender = _first_str(msg, "from", "sender", "from_address", "from_email", "author")
        if not _sender_matches_domain(sender, target_domain):
            continue
        subject = _first_str(msg, "subject", "title")
        if not subject_matches_purpose(subject, purpose):
            continue
        body = _first_str(msg, "plain_text", "text", "body", "snippet", "content")
        if not body:
            raw_html = _first_str(msg, "html")
            body = html_to_text(raw_html) if raw_html else ""
        if not body:
            continue
        if value := extract(body, purpose):
            if purpose != "login_code" or is_primary_login_subject(subject):
                return value
            if fallback_code is None:
                fallback_code = value
    return fallback_code


def _parse_http_rpc(response: httpx.Response) -> dict[str, Any]:
    content_type = response.headers.get("content-type", "").casefold()
    if "text/event-stream" in content_type:
        last_obj: dict[str, Any] | None = None
        for line in response.text.splitlines():
            if line.startswith("data:"):
                payload = line[5:].strip()
                if not payload or payload == "[DONE]":
                    continue
                try:
                    parsed = json.loads(payload)
                except ValueError:
                    continue
                if isinstance(parsed, dict):
                    last_obj = parsed
        if last_obj is None:
            raise McpMailError("mail:mcp_invalid_response")
        return last_obj
    body: Any = None
    valid = True
    try:
        body = response.json()
    except ValueError:
        valid = False
    if not valid or not isinstance(body, dict):
        raise McpMailError("mail:mcp_invalid_response")
    return body


def _read_stdio_response(lines: queue.Queue[str | None], expected_id: int, deadline: float) -> dict[str, Any]:
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise McpMailError("mail:mcp_timeout")
        try:
            raw = lines.get(timeout=remaining)
        except queue.Empty:
            raw = ""
            timed_out = True
        else:
            timed_out = False
        if timed_out:
            raise McpMailError("mail:mcp_timeout")
        if raw is None:
            raise McpMailError("mail:mcp_eof")
        text = raw.strip()
        if not text:
            continue
        obj: Any = None
        valid = True
        try:
            obj = json.loads(text)
        except ValueError:
            valid = False
        if not valid:
            raise McpMailError("mail:mcp_invalid_json")
        if isinstance(obj, dict) and obj.get("id") == expected_id:
            return obj


class McpMailAdapter(MailPort):
    """Domain-scoped JSON-RPC 2.0 MCP client over stdio (`shell=False`) or HTTP (`httpx`)."""

    def __init__(
        self,
        *,
        transport: Literal["stdio", "http"] = "stdio",
        command: str = "",
        args: Sequence[str] = (),
        url: str = "",
        tool_name: str = "search_messages",
        timeout_s: float = 15.0,
        poll_attempts: int = 3,
        poll_interval_s: float = 2.0,
        http_transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._transport = transport
        self._command = command
        self._args = tuple(args)
        self._url = url
        self._tool_name = tool_name.strip() or "search_messages"
        self._timeout_s = max(0.1, float(timeout_s))
        self._poll_attempts = max(1, int(poll_attempts))
        self._poll_interval_s = max(0.0, float(poll_interval_s))
        self._http_transport = http_transport

    def _call_stdio(self, site: str, purpose: Purpose) -> Any:
        cmd, args = validate_mcp_command(self._command, self._args)
        domain = site_domain(site)
        deadline = time.monotonic() + self._timeout_s
        spawn_failed = False
        try:
            proc = subprocess.Popen(
                [cmd, *args],
                shell=False,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        except OSError:
            spawn_failed = True
        if spawn_failed:
            raise McpMailError("mail:mcp_spawn_failed")

        lines: queue.Queue[str | None] = queue.Queue()

        def _pump() -> None:
            assert proc.stdout is not None
            try:
                for line in proc.stdout:
                    lines.put(line)
            finally:
                lines.put(None)

        reader = threading.Thread(target=_pump, daemon=True)
        reader.start()

        try:
            assert proc.stdin is not None
            init_req = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": _PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "job-automation", "version": "1.0"},
                },
            }
            proc.stdin.write(json.dumps(init_req) + "\n")
            proc.stdin.flush()
            init_resp = _read_stdio_response(lines, 1, deadline)
            err = init_resp.get("error")
            if isinstance(err, dict) and err.get("code") != -32601:
                raise McpMailError("mail:mcp_init_error")

            notif = {"jsonrpc": "2.0", "method": "notifications/initialized"}
            call_req = {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": self._tool_name,
                    "arguments": {"domain": domain, "site": site, "purpose": purpose},
                },
            }
            proc.stdin.write(json.dumps(notif) + "\n" + json.dumps(call_req) + "\n")
            proc.stdin.flush()
            resp = _read_stdio_response(lines, 2, deadline)
            if "error" in resp:
                raise McpMailError("mail:mcp_tool_error")
            result = resp.get("result")
            if isinstance(result, dict) and result.get("isError"):
                raise McpMailError("mail:mcp_tool_error")
            return result
        except BrokenPipeError:
            pass  # the failure is raised below, outside the handler, so it keeps no cause or context
        finally:
            try:
                if proc.stdin is not None:
                    proc.stdin.close()
            except OSError:
                pass
            try:
                proc.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=1.0)
        raise McpMailError("mail:mcp_pipe_closed")  # reached only after a BrokenPipeError

    async def _call_http(self, site: str, purpose: Purpose) -> Any:
        url = validate_mcp_url(self._url)
        domain = site_domain(site)
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        http_failed = False
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout_s,
                follow_redirects=False,
                trust_env=False,
                transport=self._http_transport,
            ) as client:
                init_payload = {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": _PROTOCOL_VERSION,
                        "capabilities": {},
                        "clientInfo": {"name": "job-automation", "version": "1.0"},
                    },
                }
                init_resp = await client.post(url, json=init_payload, headers=headers)
                session_id = init_resp.headers.get("mcp-session-id")
                req_headers = {**headers, **({"Mcp-Session-Id": session_id} if session_id else {})}
                if init_resp.status_code < 400:
                    init_obj = _parse_http_rpc(init_resp)
                    err = init_obj.get("error")
                    if isinstance(err, dict) and err.get("code") != -32601:
                        raise McpMailError("mail:mcp_init_error")
                    await client.post(
                        url,
                        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                        headers=req_headers,
                    )
                elif init_resp.status_code >= 500:
                    raise McpMailError("mail:mcp_http_status")

                call_payload = {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": self._tool_name,
                        "arguments": {"domain": domain, "site": site, "purpose": purpose},
                    },
                }
                call_resp = await client.post(url, json=call_payload, headers=req_headers)
                if call_resp.status_code >= 400:
                    raise McpMailError("mail:mcp_http_status")
                obj = _parse_http_rpc(call_resp)
        except httpx.HTTPError:
            http_failed = True
        if http_failed:
            raise McpMailError("mail:mcp_http_error")

        if "error" in obj:
            raise McpMailError("mail:mcp_tool_error")
        result = obj.get("result")
        if isinstance(result, dict) and result.get("isError"):
            raise McpMailError("mail:mcp_tool_error")
        return result

    async def _query_once(self, site: str, purpose: Purpose) -> Any:
        if self._transport == "http":
            return await self._call_http(site, purpose)
        return await asyncio.to_thread(self._call_stdio, site, purpose)

    async def message(self, site: str, purpose: Purpose) -> str | None:
        for attempt in range(self._poll_attempts):
            result = await self._query_once(site, purpose)
            code = _select_site_code(result, site, purpose)
            if code is not None:
                return code
            if attempt + 1 < self._poll_attempts and self._poll_interval_s > 0:
                await asyncio.sleep(self._poll_interval_s)
        return None


class FallbackMailPort(MailPort):
    """Try primary (MCP) mail first; fall back on None or transport error to fallback (IMAP)."""

    def __init__(self, primary: MailPort | None, fallback: MailPort | None) -> None:
        self._primary = primary
        self._fallback = fallback

    async def message(self, site: str, purpose: Purpose) -> str | None:
        if self._primary is not None:
            try:
                value = await self._primary.message(site, purpose)
            except MailNotAuthorized:
                raise
            except (DomainError, OSError, TimeoutError, httpx.HTTPError, ValueError):
                if self._fallback is None:
                    raise
                value = None
            if value is not None and value.strip():
                return value
        if self._fallback is not None:
            return await self._fallback.message(site, purpose)
        return None
