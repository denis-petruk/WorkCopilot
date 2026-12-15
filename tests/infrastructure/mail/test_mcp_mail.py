"""S36-03: McpMailAdapter (stdio & HTTP), FallbackMailPort, MCP settings validation, and IMAP login_code."""

from __future__ import annotations

import asyncio
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import cast

import pytest

from job_automation.benchmarks.forms import CASES_ROOT
from job_automation.benchmarks.tailor import build_candidate
from job_automation.entrypoints.config import AppSettings, ConfigurationError
from job_automation.forms.application.toolbox import FormToolbox, SecretVault
from job_automation.forms.domain.page import AuthControl, FormField, PageSnapshot
from job_automation.forms.ports import MailNotAuthorized, PagePort, Purpose
from job_automation.infrastructure.mail import imap
from job_automation.infrastructure.mail.mcp_mail import FallbackMailPort, McpMailAdapter, McpMailError

_STDIO_SERVER_SCRIPT = """
import json
import sys
from pathlib import Path

config = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
state_file = Path(sys.argv[2])
count = int(state_file.read_text(encoding="utf-8")) if state_file.exists() else 0
count += 1
state_file.write_text(str(count), encoding="utf-8")

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    req = json.loads(line)
    method = req.get("method")
    if method == "initialize":
        resp = {"jsonrpc": "2.0", "id": req["id"], "result": {"protocolVersion": "2024-11-05", "capabilities": {}}}
        sys.stdout.write(json.dumps(resp) + "\\n")
        sys.stdout.flush()
    elif method == "notifications/initialized":
        continue
    elif method == "tools/call":
        delay_first = bool(config.get("empty_first")) and count == 1
        msgs = [] if delay_first else config.get("messages", [])
        resp = {
            "jsonrpc": "2.0",
            "id": req["id"],
            "result": {"content": [{"type": "text", "text": json.dumps({"messages": msgs})}], "isError": False},
        }
        sys.stdout.write(json.dumps(resp) + "\\n")
        sys.stdout.flush()
"""


class _FakeImap:
    def __init__(self, code: str | None = "991122", *, authorized: bool = True) -> None:
        self.code = code
        self.authorized = authorized
        self.calls: list[tuple[str, Purpose]] = []

    async def message(self, site: str, purpose: Purpose) -> str | None:
        self.calls.append((site, purpose))
        if not self.authorized:
            raise MailNotAuthorized
        return self.code


class _FakeAuthPage:
    def __init__(self) -> None:
        self.index = 0
        self.filled_auth: list[tuple[str, str]] = []
        self.clicked_auth: list[str] = []
        self.snapshots = [
            PageSnapshot(
                auth=True,
                auth_step="code_entry",
                auth_controls=(
                    AuthControl(id="otp", kind="code", label="Login code", visible=True),
                    AuthControl(id="ver", kind="submit_code", label="Verify", visible=True),
                ),
            ),
            PageSnapshot(fields=(FormField(id="fn", label="First name", kind="text", required=True),), final=True),
        ]

    async def snapshot(self) -> PageSnapshot:
        return self.snapshots[min(self.index, len(self.snapshots) - 1)]

    async def fill_auth_control(self, control_id: str, value: str) -> None:
        self.filled_auth.append((control_id, value))

    async def click_auth(self, control_id: str) -> None:
        self.clicked_auth.append(control_id)
        if control_id == "ver":
            self.index = 1

    async def wait_settle(self, timeout_ms: int = 4000) -> None:
        return None


def _start_http_mcp_server(messages: list[dict[str, str]]) -> tuple[ThreadingHTTPServer, str]:
    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return None

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8")
            req = json.loads(raw)
            method = req.get("method")
            if method == "initialize":
                body = json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": {"capabilities": {}}})
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Mcp-Session-Id", "sess-1")
                self.end_headers()
                self.wfile.write(body.encode("utf-8"))
                return
            if method == "notifications/initialized":
                self.send_response(202)
                self.end_headers()
                return
            body = json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": req["id"],
                    "result": {"content": [{"type": "text", "text": json.dumps({"messages": messages})}]},
                }
            )
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body.encode("utf-8"))

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    host_str = host.decode("ascii") if isinstance(host, bytes) else host
    return server, f"http://{host_str}:{port}/mcp"


def test_mcp_mail_settings_validation_and_env_aliases(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:  # S36-03
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "app"))
    defaults = AppSettings()
    assert defaults.mcp_mail_enabled is False
    assert defaults.mcp_mail_transport == "stdio"
    assert defaults.mcp_mail_tool_name == "search_messages"
    assert defaults.mcp_mail_timeout_s == 15.0
    assert defaults.mcp_mail_poll_attempts == 3
    assert defaults.mcp_mail_poll_interval_s == 2.0

    monkeypatch.setenv("MCP_MAIL_ENABLED", "true")
    monkeypatch.setenv("MCP_MAIL_TRANSPORT", "http")
    monkeypatch.setenv("MCP_MAIL_URL", "http://127.0.0.1:8765/mcp")
    monkeypatch.setenv("MCP_MAIL_POLL_ATTEMPTS", "4")
    monkeypatch.setenv("MCP_MAIL_POLL_INTERVAL_S", "0.5")
    loaded = AppSettings()
    assert loaded.mcp_mail_enabled is True
    assert loaded.mcp_mail_transport == "http"
    assert loaded.mcp_mail_url == "http://127.0.0.1:8765/mcp"
    assert loaded.mcp_mail_poll_attempts == 4
    assert loaded.mcp_mail_poll_interval_s == 0.5

    for bad_cmd in ("sh -c id", "/bin/bash", "mcp; rm -rf /", "mcp && echo hi", "mcp | cat"):
        with pytest.raises(ConfigurationError):
            AppSettings(
                app_data_root=tmp_path / "app",
                mcp_mail_enabled=True,
                mcp_mail_transport="stdio",
                mcp_mail_command=bad_cmd,
            )

    for bad_url in ("ftp://mail.example.test", "javascript:alert(1)", "http://user:pw@127.0.0.1:8080/mcp", "not-a-url"):
        with pytest.raises(ConfigurationError):
            AppSettings(
                app_data_root=tmp_path / "app",
                mcp_mail_enabled=True,
                mcp_mail_transport="http",
                mcp_mail_url=bad_url,
            )

    with pytest.raises(ConfigurationError):
        AppSettings(
            app_data_root=tmp_path / "app",
            mcp_mail_enabled=True,
            mcp_mail_transport="stdio",
            mcp_mail_command="",
        )


def test_mcp_mail_adapter_fetches_site_scoped_code_and_falls_back_to_imap(tmp_path: Path) -> None:  # S36-03
    script = tmp_path / "fake_mcp_mail.py"
    script.write_text(_STDIO_SERVER_SCRIPT, encoding="utf-8")
    cfg_file = tmp_path / "cfg.json"
    state_file = tmp_path / "state.txt"

    # 1. Stdio MCP: polling + cross-site rejection + site-scoped verification & login_code
    cfg_file.write_text(
        json.dumps(
            {
                "empty_first": True,
                "messages": [
                    {
                        "from": "noreply@other-company.test",
                        "subject": "Your verification code",
                        "body": "Wrong site code: 111111",
                    },
                    {
                        "from": "noreply@badexample.test",
                        "subject": "Your verification code",
                        "body": "Spoofed suffix code: 222222",
                    },
                    {
                        "from": "no-reply@mail.example.test",
                        "subject": "Verify your email",
                        "body": "Enter verification code 739204 to confirm.",
                    },
                    {
                        "from": "login@boards.example.test",
                        "subject": "Your one-time login code",
                        "body": "Your sign-in code is 582914.",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    stdio_mcp = McpMailAdapter(
        transport="stdio",
        command=sys.executable,
        args=(str(script), str(cfg_file), str(state_file)),
        timeout_s=5.0,
        poll_attempts=2,
        poll_interval_s=0.0,
    )
    assert asyncio.run(stdio_mcp.message("boards.example.test", "verification")) == "739204"
    assert asyncio.run(stdio_mcp.message("boards.example.test", "login_code")) == "582914"
    assert asyncio.run(stdio_mcp.message("unrelated.test", "verification")) is None
    assert "739204" not in repr(stdio_mcp.__dict__) and "582914" not in repr(stdio_mcp.__dict__)

    # 2. HTTP MCP: local server on 127.0.0.1 enforces domain match
    server, url = _start_http_mcp_server(
        [
            {"from": "security@evil.test", "subject": "Login code", "body": "Code 000999"},
            {"from": "auth@mail.example.test", "subject": "Sign-in code", "body": "Passcode: 849201"},
        ]
    )
    try:
        http_mcp = McpMailAdapter(
            transport="http",
            url=url,
            timeout_s=5.0,
            poll_attempts=1,
            poll_interval_s=0.0,
        )
        assert asyncio.run(http_mcp.message("jobs.example.test", "login_code")) == "849201"
        assert asyncio.run(http_mcp.message("different.test", "login_code")) is None
        assert "849201" not in repr(http_mcp.__dict__)
    finally:
        server.shutdown()
        server.server_close()

    # 3. FallbackMailPort: MCP primary, IMAP fallback on None/failure, MailNotAuthorized propagates
    fake_imap = _FakeImap("445566")
    port_ok = FallbackMailPort(stdio_mcp, fake_imap)
    assert asyncio.run(port_ok.message("boards.example.test", "login_code")) == "582914"
    assert fake_imap.calls == []

    # Transport failure -> falls back to IMAP
    broken_mcp = McpMailAdapter(
        transport="stdio",
        command=sys.executable,
        args=("-c", "import sys; sys.exit(2)"),
        timeout_s=5.0,
        poll_attempts=1,
        poll_interval_s=0.0,
    )
    with pytest.raises(McpMailError):
        asyncio.run(broken_mcp.message("boards.example.test", "verification"))

    fallback_port = FallbackMailPort(broken_mcp, fake_imap)
    assert asyncio.run(fallback_port.message("boards.example.test", "verification")) == "445566"
    assert fake_imap.calls == [("boards.example.test", "verification")]

    # Primary returns None -> falls back to IMAP
    none_port = FallbackMailPort(stdio_mcp, fake_imap)
    assert asyncio.run(none_port.message("unrelated.test", "login_code")) == "445566"

    # MailNotAuthorized propagates cleanly
    unauth_port = FallbackMailPort(stdio_mcp, _FakeImap(authorized=False))
    with pytest.raises(MailNotAuthorized):
        asyncio.run(unauth_port.message("unrelated.test", "verification"))

    # 4. Opaque OTP handle through FormToolbox: purged after apply, zero raw OTPs stored
    raw_cand = json.loads((CASES_ROOT / "tuning" / "cases-v1.json").read_text(encoding="utf-8"))["candidate"]
    vault = SecretVault()
    page = _FakeAuthPage()
    toolbox = FormToolbox(
        site="boards.example.test",
        page=cast(PagePort, page),
        candidate=build_candidate(raw_cand),
        mail=port_ok,
        vault=vault,
    )

    async def apply_otp() -> None:
        fetched = await toolbox.fetch_email_verification_code("login_code")
        assert fetched["found"] is True
        otp_handle = str(fetched["otp_handle"])
        assert "582914" not in repr(fetched)
        applied = await toolbox.apply_email_verification_code(otp_handle, "ver")
        assert applied["ok"] is True
        assert ("otp", "582914") in page.filled_auth
        assert vault.get(otp_handle) is None

    asyncio.run(apply_otp())


def test_imap_login_code_subject_and_extract() -> None:  # S36-03
    assert "login_code" in imap._WORDS
    pattern = imap._WORDS["login_code"]
    assert any(
        __import__("re").search(pattern, subj, __import__("re").IGNORECASE)
        for subj in ("Your login code", "One-time passcode for Greenhouse", "Sign-in verification")
    )
    assert not __import__("re").search(pattern, "Weekly job digest", __import__("re").IGNORECASE)
    assert imap.extract("Your login code is 314159", "login_code") == "314159"
    assert imap.extract("Enter security code: AB12CD34 to continue", "login_code") == "AB12CD34"
    assert imap.extract("Open https://example.test/login without code", "login_code") is None


def _assert_clean(exc: BaseException) -> None:
    assert isinstance(exc, McpMailError)
    assert exc.__cause__ is None and exc.__context__ is None


def test_mcp_mail_errors_keep_no_vendor_cause_or_context(tmp_path: Path) -> None:  # G5, F4
    import httpx

    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connect failed http://user-host.invalid/secret")

    http = McpMailAdapter(
        transport="http",
        url="http://mail.invalid/mcp",
        poll_attempts=1,
        http_transport=httpx.MockTransport(boom),
    )
    with pytest.raises(McpMailError) as http_exc:
        asyncio.run(http.message("jobs.example.test", "verification"))
    _assert_clean(http_exc.value)

    def not_json(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"not json", headers={"content-type": "application/json"})

    bad_json = McpMailAdapter(
        transport="http",
        url="http://mail.invalid/mcp",
        poll_attempts=1,
        http_transport=httpx.MockTransport(not_json),
    )
    with pytest.raises(McpMailError) as json_exc:
        asyncio.run(bad_json.message("jobs.example.test", "verification"))
    _assert_clean(json_exc.value)

    spawn = McpMailAdapter(transport="stdio", command=str(tmp_path / "no-such-binary"), poll_attempts=1)
    with pytest.raises(McpMailError) as spawn_exc:
        asyncio.run(spawn.message("jobs.example.test", "verification"))
    _assert_clean(spawn_exc.value)
    assert str(tmp_path) not in str(spawn_exc.value)

    script = tmp_path / "garbage.py"
    script.write_text("import sys\nsys.stdin.readline()\nprint('not json')\nsys.stdout.flush()\n", encoding="utf-8")
    garbage = McpMailAdapter(transport="stdio", command=sys.executable, args=(str(script),), poll_attempts=1)
    with pytest.raises(McpMailError) as stdio_exc:
        asyncio.run(garbage.message("jobs.example.test", "verification"))
    _assert_clean(stdio_exc.value)
