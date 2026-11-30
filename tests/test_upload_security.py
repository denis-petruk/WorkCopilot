import asyncio
from pathlib import Path

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from infrastructure.mcp_browser_server import create_browser_mcp_server
from infrastructure.playwright_driver import validate_upload_pdf_path


def test_upload_pdf_is_confined_to_explicit_roots(tmp_path: Path) -> None:
    root = tmp_path / "output"
    root.mkdir()
    allowed = root / "resume.pdf"
    allowed.write_bytes(b"%PDF-1.4\n%%EOF\n")
    outside = tmp_path / "private.pdf"
    outside.write_bytes(b"%PDF-1.4\n%%EOF\n")
    escape = root / "escape.pdf"
    escape.symlink_to(outside)

    assert validate_upload_pdf_path(allowed, allowed_roots=(root,)) == allowed.resolve()
    for path in (outside, root / ".." / "private.pdf", escape):
        with pytest.raises(ValueError):
            validate_upload_pdf_path(path, allowed_roots=(root,))
    with pytest.raises(ValueError):
        validate_upload_pdf_path(allowed, allowed_roots=())


def test_mcp_upload_refuses_unapproved_file_even_with_injected_driver(tmp_path: Path) -> None:
    class Browser:
        uploaded: list[str] = []

        async def upload(self, selector: str, file_path: str) -> None:
            self.uploaded.append(file_path)

    root = tmp_path / "approved"
    root.mkdir()
    allowed = root / "resume.pdf"
    allowed.write_bytes(b"%PDF-1.4\n%%EOF\n")
    outside = tmp_path / "private.pdf"
    outside.write_bytes(b"%PDF-1.4\n%%EOF\n")
    browser = Browser()
    server = create_browser_mcp_server(browser, upload_roots=(root,))

    async def exercise() -> None:
        async with Client(server) as client:
            with pytest.raises(ToolError):
                await client.call_tool("upload_file", {"selector": "#file", "file_path": str(outside)})
            await client.call_tool("upload_file", {"selector": "#file", "file_path": str(allowed)})

    asyncio.run(exercise())
    assert browser.uploaded == [str(allowed)]


def test_default_mcp_driver_receives_authorized_roots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from infrastructure import mcp_browser_server

    received: list[tuple[Path, ...]] = []

    class Browser:
        def __init__(self, *, upload_roots: tuple[Path, ...] = ()) -> None:
            received.append(upload_roots)

    monkeypatch.setattr(mcp_browser_server, "PlaywrightFormDriver", Browser)
    create_browser_mcp_server(upload_roots=(tmp_path,))
    assert received == [(tmp_path,)]
