"""Capability-bounded 5-tool FastMCP browser server and McpBrowserFormDriver adapter."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Literal

from fastmcp import Client as FastMCPClient
from fastmcp import FastMCP

from application.ports import BrowserFormDriver
from domain.application import AuthScreen, FormField
from infrastructure.playwright_driver import PlaywrightFormDriver, validate_upload_pdf_path

ALLOWED_TOOLS = frozenset({"open_job", "extract_fields", "fill_field", "upload_file", "close_browser"})


def create_browser_mcp_server(
    driver: BrowserFormDriver | None = None, *, upload_roots: tuple[Path, ...] = ()
) -> FastMCP:
    """Create the capability-bounded FastMCP('job-agent-browser') server exposing only 5 safe tools."""
    active_driver = driver if driver is not None else PlaywrightFormDriver(upload_roots=upload_roots)
    mcp = FastMCP("job-agent-browser")

    @mcp.tool()
    async def open_job(url: str) -> str:
        """Open an ATS job application URL in the browser and return the opened URL."""
        await active_driver.open(url)
        return url

    @mcp.tool()
    async def extract_fields() -> list[dict[str, Any]]:
        """Extract visible ATS form fields from the current page as structured dictionaries."""
        fields = await active_driver.extract_fields()
        return [field.model_dump(mode="json") for field in fields]

    @mcp.tool()
    async def fill_field(selector: str, value: str | bool | list[str]) -> str:
        """Fill a single ATS form control matching the given CSS selector."""
        await active_driver.fill(selector, value)
        return f"filled:{selector}"

    @mcp.tool()
    async def upload_file(selector: str, file_path: str) -> str:
        """Upload a local PDF document to the specified ATS file input selector."""
        validated = validate_upload_pdf_path(file_path, allowed_roots=upload_roots)
        await active_driver.upload(selector, str(validated))
        return f"uploaded:{selector}"

    @mcp.tool()
    async def close_browser() -> str:
        """Close the active browser context and release Playwright resources."""
        await active_driver.close()
        return "closed"

    return mcp


def _unwrap_mcp_result(result: Any) -> Any:
    """Extract structured Python data from a FastMCP call_tool result."""
    if hasattr(result, "data") and result.data is not None:
        return result.data
    content = getattr(result, "content", None) or []
    texts: list[str] = []
    for item in content:
        txt = getattr(item, "text", None)
        if isinstance(txt, str):
            texts.append(txt)
    joined = "\n".join(texts).strip()
    if not joined:
        return None
    try:
        return json.loads(joined)
    except Exception:
        return joined


class McpBrowserFormDriver:
    """BrowserFormDriver routing the 5 allowlisted tools over FastMCP and delegating wizard/auth checks."""

    ALLOWED_TOOLS = ALLOWED_TOOLS

    def __init__(
        self,
        driver: BrowserFormDriver | None = None,
        *,
        server: FastMCP | None = None,
        upload_roots: tuple[Path, ...] = (),
    ) -> None:
        self._driver: BrowserFormDriver = (
            driver if driver is not None else PlaywrightFormDriver(upload_roots=upload_roots)
        )
        self._server: FastMCP = server if server is not None else create_browser_mcp_server(
            self._driver, upload_roots=upload_roots
        )
        self._client: FastMCPClient | None = None
        self._client_loop: asyncio.AbstractEventLoop | None = None

    async def _ensure_client(self) -> FastMCPClient:
        loop = asyncio.get_running_loop()
        if self._client is not None and self._client_loop is loop:
            return self._client
        if self._client is not None:
            try:
                await self._client.__aexit__(None, None, None)
            except Exception:
                pass
            self._client = None
            self._client_loop = None
        client = FastMCPClient(self._server)
        await client.__aenter__()
        self._client = client
        self._client_loop = loop
        return client

    async def _close_client(self) -> None:
        client = self._client
        self._client = None
        self._client_loop = None
        if client is not None:
            try:
                await client.__aexit__(None, None, None)
            except Exception:
                pass

    async def _call_tool(self, tool_name: str, arguments: dict[str, Any] | None = None) -> Any:
        if tool_name not in self.ALLOWED_TOOLS:
            raise PermissionError(f"Browser MCP tool '{tool_name}' is not in ALLOWED_TOOLS")
        client = await self._ensure_client()
        result = await client.call_tool(tool_name, arguments or {})
        return _unwrap_mcp_result(result)

    async def open(self, url: str) -> None:
        await self._call_tool("open_job", {"url": url})

    async def extract_fields(self) -> list[FormField]:
        raw = await self._call_tool("extract_fields", {})
        if not isinstance(raw, list):
            return []
        return [FormField.model_validate(item) for item in raw]

    async def fill(self, selector: str, value: str | bool | list[str]) -> None:
        await self._call_tool("fill_field", {"selector": selector, "value": value})

    async def upload(self, selector: str, file_path: Path | str) -> None:
        await self._call_tool("upload_file", {"selector": selector, "file_path": str(file_path)})

    async def close(self) -> None:
        try:
            await self._call_tool("close_browser", {})
        finally:
            await self._close_client()

    async def has_active_page(self) -> bool:
        return await self._driver.has_active_page()

    async def has_final_submit(self) -> bool:
        return await self._driver.has_final_submit()

    async def read_job_posting(self, url: str) -> dict[str, Any]:
        return await self._driver.read_job_posting(url)

    async def enter_application_form(self, *, prefer_autofill: bool = True) -> bool:
        return await self._driver.enter_application_form(prefer_autofill=prefer_autofill)

    async def detect_blocker(self) -> str | None:
        return await self._driver.detect_blocker()

    async def detect_auth_screen(self) -> AuthScreen | None:
        return await self._driver.detect_auth_screen()

    async def switch_to_auth_mode(self, mode: Literal["sign_in", "create_account"]) -> bool:
        return await self._driver.switch_to_auth_mode(mode)

    async def submit_create_account(self, email: str, password: str) -> tuple[str, str]:
        return await self._driver.submit_create_account(email, password)

    async def submit_sign_in(self, email: str, password: str) -> tuple[str, str]:
        return await self._driver.submit_sign_in(email, password)

    async def submit_verification_code(self, code: str) -> tuple[str, str]:
        return await self._driver.submit_verification_code(code)

    async def open_verification_link(self, url: str) -> bool:
        return await self._driver.open_verification_link(url)

    async def advance_step(self) -> bool:
        return await self._driver.advance_step()

    async def get_validation_errors(self) -> list[str]:
        return await self._driver.get_validation_errors()

    async def expand_repeater_section(self, section_kind: str, target_count: int) -> int:
        return await self._driver.expand_repeater_section(section_kind, target_count)
