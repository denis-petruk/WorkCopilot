"""Site-scoped MCP mail adapter (stdio JSON-RPC with shell=False or HTTP) and IMAP fallback wrapper."""

from __future__ import annotations

import asyncio
import contextlib
import json
import queue
import re
import subprocess
import threading
import time
from collections.abc import Iterator, Sequence
from email.utils import parseaddr
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

import httpx

from job_automation.forms.ports import MailNotAuthorized, MailPort, Purpose
from job_automation.infrastructure.mail.imap import (
    first_code,
    html_to_text,
    site_domain,
    subject_matches_purpose,
)
from job_automation.shared.errors import DomainError

_SHELL_BINARIES = frozenset({
    "sh", "bash", "zsh", "dash", "ksh", "csh", "tcsh", "fish",
    "cmd", "cmd.exe", "powershell", "powershell.exe", "pwsh",
})
_UNSAFE_CMD_CHARS = re.compile(r"[\s;&|`$<>(){}*?\x00-\x1f\x7f]")
_INITIALIZE: dict[str, Any] = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2024-11-05",
        "capabilities": {},
        "clientInfo": {"name": "job-automation", "version": "1.0"},
    },
}
_INITIALIZED = {"jsonrpc": "2.0", "method": "notifications/initialized"}
_LIST_KEYS = ("messages", "items", "results", "emails")
_SENDER_KEYS = ("from", "sender", "from_address", "from_email")
_CONTENT_KEYS = ("body", "text", "snippet", "plain_text", "html", "subject")
_NOTHING = object()  # no line in time, or text that is not JSON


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
    headers = mapping.get("headers")
    for source in (mapping, headers if isinstance(headers, dict) else {}):
        for key in keys:
            val = source.get(key)
            if isinstance(val, str) and val.strip():
                return val
    return ""


def _decode(text: str | bytes) -> Any:
    with contextlib.suppress(ValueError):
        return json.loads(text)
    return _NOTHING


def _dicts(value: Any) -> list[dict[str, Any]]:
    return [elem for elem in value if isinstance(elem, dict)] if isinstance(value, list) else []


def _messages_in(item: Any) -> list[dict[str, Any]]:
    """The messages one payload holds: a list of them, one under a usual key, or the payload itself."""
    if not isinstance(item, dict):
        return _dicts(item)
    messages = [message for key in _LIST_KEYS for message in _dicts(item.get(key))]
    if any(k in item for k in _SENDER_KEYS) and any(k in item for k in _CONTENT_KEYS):
        messages.append(item)
    return messages


def _extract_messages(result: Any) -> list[dict[str, Any]]:
    """Normalize MCP tools/call responses into candidate message dicts."""
    if not isinstance(result, dict):
        return []
    candidates: list[Any] = []
    if "structuredContent" in result:
        candidates.append(result["structuredContent"])
    content = result.get("content")
    for block in content if isinstance(content, list) else ():
        if isinstance(block, dict) and isinstance(block.get("text"), str):
            candidates.append(_decode(block["text"]))
    candidates.append(result)
    return [message for item in candidates for message in _messages_in(item)]


def _site_messages(result: Any, site: str, purpose: Purpose) -> Iterator[tuple[str, str]]:
    """(subject, body) of the returned messages sent by the site's own domain with a fitting subject."""
    target_domain = site_domain(site)
    for msg in _extract_messages(result):
        sender = _first_str(msg, *_SENDER_KEYS, "author")
        subject = _first_str(msg, "subject", "title")
        if not _sender_matches_domain(sender, target_domain) or not subject_matches_purpose(subject, purpose):
            continue
        body = _first_str(msg, "plain_text", "text", "body", "snippet", "content")
        yield subject, body or html_to_text(_first_str(msg, "html"))


def _parse_http_rpc(response: httpx.Response) -> dict[str, Any]:
    if "text/event-stream" in response.headers.get("content-type", "").casefold():
        lines = response.text.splitlines()
        events = [_decode(line[5:].strip()) for line in lines if line.startswith("data:")]
        body = next((event for event in reversed(events) if isinstance(event, dict)), None)
    else:
        body = _decode(response.content)
    if not isinstance(body, dict):
        raise McpMailError("mail:mcp_invalid_response")
    return body


def _check_initialized(response: dict[str, Any]) -> None:
    """A server without ``initialize`` (method not found) is still usable."""
    err = response.get("error")
    if isinstance(err, dict) and err.get("code") != -32601:
        raise McpMailError("mail:mcp_init_error")


def _tool_result(response: dict[str, Any]) -> Any:
    result = response.get("result")
    if "error" in response or (isinstance(result, dict) and result.get("isError")):
        raise McpMailError("mail:mcp_tool_error")
    return result


def _next_line(lines: queue.Queue[str | None], timeout: float) -> object:
    if timeout > 0:
        with contextlib.suppress(queue.Empty):
            return lines.get(timeout=timeout)
    return _NOTHING


def _read_stdio_response(lines: queue.Queue[str | None], expected_id: int, deadline: float) -> dict[str, Any]:
    while True:
        raw = _next_line(lines, deadline - time.monotonic())
        if raw is _NOTHING:
            raise McpMailError("mail:mcp_timeout")
        if not isinstance(raw, str):
            raise McpMailError("mail:mcp_eof")
        if not raw.strip():
            continue
        obj = _decode(raw.strip())
        if obj is _NOTHING:
            raise McpMailError("mail:mcp_invalid_json")
        if isinstance(obj, dict) and obj.get("id") == expected_id:
            return obj


def _spawn(argv: list[str]) -> subprocess.Popen[str]:
    with contextlib.suppress(OSError):
        return subprocess.Popen(
            argv,
            shell=False,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    raise McpMailError("mail:mcp_spawn_failed")


def _reader(proc: subprocess.Popen[str]) -> queue.Queue[str | None]:
    """The server's output lines, read on a thread so that waiting for one can time out; None marks the end."""
    lines: queue.Queue[str | None] = queue.Queue()

    def pump() -> None:
        assert proc.stdout is not None
        try:
            for line in proc.stdout:
                lines.put(line)
        finally:
            lines.put(None)

    threading.Thread(target=pump, daemon=True).start()
    return lines


def _send(proc: subprocess.Popen[str], *messages: dict[str, Any]) -> None:
    assert proc.stdin is not None
    proc.stdin.write("".join(json.dumps(message) + "\n" for message in messages))
    proc.stdin.flush()


def _shut_down(proc: subprocess.Popen[str]) -> None:
    with contextlib.suppress(OSError):
        if proc.stdin is not None:
            proc.stdin.close()
    try:
        proc.wait(timeout=0.5)
    except subprocess.TimeoutExpired:
        proc.terminate()
        try:
            proc.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=1.0)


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

    def _tool_call(self, site: str, purpose: Purpose) -> dict[str, Any]:
        arguments = {"domain": site_domain(site), "site": site, "purpose": purpose}
        return {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": self._tool_name, "arguments": arguments},
        }

    def _call_stdio(self, site: str, purpose: Purpose) -> Any:
        cmd, args = validate_mcp_command(self._command, self._args)
        deadline = time.monotonic() + self._timeout_s
        proc = _spawn([cmd, *args])
        lines = _reader(proc)
        try:
            with contextlib.suppress(BrokenPipeError):  # raised below, so it keeps no cause or context
                _send(proc, _INITIALIZE)
                _check_initialized(_read_stdio_response(lines, 1, deadline))
                _send(proc, _INITIALIZED, self._tool_call(site, purpose))
                return _tool_result(_read_stdio_response(lines, 2, deadline))
        finally:
            _shut_down(proc)
        raise McpMailError("mail:mcp_pipe_closed")

    async def _handshake(self, client: httpx.AsyncClient, url: str, headers: dict[str, str]) -> dict[str, str]:
        """Initialize and return the headers for the calls that follow; a 4xx server is called without it."""
        response = await client.post(url, json=_INITIALIZE, headers=headers)
        session_id = response.headers.get("mcp-session-id")
        if session_id:
            headers = {**headers, "Mcp-Session-Id": session_id}
        if response.status_code >= 500:
            raise McpMailError("mail:mcp_http_status")
        if response.status_code < 400:
            _check_initialized(_parse_http_rpc(response))
            await client.post(url, json=_INITIALIZED, headers=headers)
        return headers

    async def _call_http(self, site: str, purpose: Purpose) -> Any:
        url = validate_mcp_url(self._url)
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        with contextlib.suppress(httpx.HTTPError):  # raised below, so it keeps no cause or context
            async with httpx.AsyncClient(
                timeout=self._timeout_s, follow_redirects=False, trust_env=False, transport=self._http_transport
            ) as client:
                headers = await self._handshake(client, url, headers)
                response = await client.post(url, json=self._tool_call(site, purpose), headers=headers)
                if response.status_code >= 400:
                    raise McpMailError("mail:mcp_http_status")
                return _tool_result(_parse_http_rpc(response))
        raise McpMailError("mail:mcp_http_error")

    async def _query_once(self, site: str, purpose: Purpose) -> Any:
        if self._transport == "http":
            return await self._call_http(site, purpose)
        return await asyncio.to_thread(self._call_stdio, site, purpose)

    async def message(self, site: str, purpose: Purpose) -> str | None:
        for attempt in range(self._poll_attempts):
            result = await self._query_once(site, purpose)
            code = first_code(_site_messages(result, site, purpose), purpose)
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
