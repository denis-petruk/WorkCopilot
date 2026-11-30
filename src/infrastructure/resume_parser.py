"""Résumé file decoder (.pdf, .docx, .md, .txt) implementing application.ports.ResumeParser."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

from application.ports import ParsedResume
from domain.text import SUPPORTED_RESUME_EXTENSIONS

SUPPORTED_EXTENSIONS: tuple[str, ...] = SUPPORTED_RESUME_EXTENSIONS
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_PDF_PAGES = 50
MAX_DECODED_CHARS = 2_000_000

_MARKDOWN_LINK = re.compile(r"\[[^\]]+\]\((https?://[^)\s]+)\)")
_BARE_URL = re.compile(
    r"(?<!@)\b(?:https?://[^\s)>,;]+|"
    r"(?:www\.|(?:linkedin|github|gitlab)\.com/|[a-z0-9-]+\.(?:vercel\.app|netlify\.app|github\.io))"
    r"[^\s)>,;]*)",
    re.IGNORECASE,
)


def _read_pdf(path: Path) -> tuple[str, list[str]]:
    """Decode raw page text and clickable /URI links from a PDF."""
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    if reader.is_encrypted:
        raise ValueError("Encrypted PDFs are not supported")
    if len(reader.pages) > MAX_PDF_PAGES:
        raise ValueError(f"PDF exceeds the {MAX_PDF_PAGES}-page limit")

    pages_text: list[str] = []
    links: list[str] = []
    total_chars = 0

    for page in reader.pages:
        page_text = (page.extract_text() or "").strip()
        total_chars += len(page_text)
        if total_chars > MAX_DECODED_CHARS:
            raise ValueError("PDF text exceeds safety limit")
        if page_text:
            pages_text.append(page_text)

        for ref in page.get("/Annots") or []:
            try:
                uri = (ref.get_object().get("/A") or {}).get("/URI")
                if not uri:
                    continue
                url = (uri.decode("utf-8", "ignore") if isinstance(uri, bytes) else str(uri)).strip()
                if url and url not in links:
                    links.append(url)
            except Exception:
                continue

    return "\n\n".join(pages_text), links


def _collect_docx_links(element: Any, part: Any, links: list[str]) -> None:
    """Append unique external hyperlink targets from a DOCX XML element."""
    from docx.oxml.ns import qn

    for hyperlink in element.iter(qn("w:hyperlink")):
        rel_id = hyperlink.get(qn("r:id"))
        if rel_id and rel_id in part.rels:
            target = getattr(part.rels[rel_id], "target_ref", None)
            if isinstance(target, str) and target.strip() and target.strip() not in links:
                links.append(target.strip())


def _extract_docx_table_rows(table: Any) -> list[str]:
    """Flatten a DOCX table into pipe-separated unique cell rows."""
    rows: list[str] = []
    for row in table.rows:
        seen_cells: set[int] = set()
        values: list[str] = []
        for cell in row.cells:
            if id(cell._tc) in seen_cells:
                continue
            seen_cells.add(id(cell._tc))
            cell_text = " | ".join(p.text.strip() for p in cell.paragraphs if p.text.strip())
            if cell_text and cell_text not in values:
                values.append(cell_text)
        if values:
            rows.append(" | ".join(values))
    return rows


def _read_docx(path: Path) -> tuple[str, list[str]]:
    """Decode headers, footers, reading-order paragraphs, tables, and hyperlinks from DOCX."""
    from docx import Document

    doc = Document(str(path))
    chunks: list[str] = []
    links: list[str] = []

    for section in doc.sections:
        for container in (section.header, section.footer):
            _collect_docx_links(container._element, container.part, links)
            chunks.extend(p.text.strip() for p in container.paragraphs if p.text.strip())

    _collect_docx_links(doc.element.body, doc.part, links)
    paragraphs = {p._element: p for p in doc.paragraphs}
    tables = {t._element: t for t in doc.tables}

    for child in doc.element.body:
        if child in paragraphs:
            text = paragraphs[child].text.strip()
            if text:
                chunks.append(text)
        elif child in tables:
            chunks.extend(_extract_docx_table_rows(tables[child]))

    combined = "\n".join(chunks)
    if len(combined) > MAX_DECODED_CHARS:
        raise ValueError("DOCX text exceeds safety limit")
    return combined, links


def _read_text(path: Path) -> tuple[str, list[str]]:
    """Read raw .md or .txt text verbatim and collect Markdown and bare URLs."""
    text = path.read_text(encoding="utf-8", errors="replace")
    if len(text) > MAX_DECODED_CHARS:
        raise ValueError("Text file exceeds safety limit")

    links: list[str] = []
    for raw_url in (*_MARKDOWN_LINK.findall(text), *_BARE_URL.findall(text)):
        url = raw_url.rstrip(".,;)")
        if not url.lower().startswith(("http://", "https://")):
            url = f"https://{url}"
        if url not in links:
            links.append(url)
    return text, links


class FileResumeParser:
    """Universal local résumé decoder supporting .pdf, .docx, .md, and .txt."""

    @staticmethod
    def parse(path: Path | str) -> ParsedResume:
        target = Path(path).expanduser()
        if not target.is_file():
            raise FileNotFoundError(f"Résumé file not found: {target}")

        raw_bytes = target.read_bytes()
        if len(raw_bytes) > MAX_FILE_BYTES:
            raise ValueError(f"Résumé file exceeds {MAX_FILE_BYTES // (1024 * 1024)} MiB limit")

        suffix = target.suffix.casefold()
        if suffix not in SUPPORTED_EXTENSIONS:
            raise ValueError(
                f"Unsupported résumé format '{suffix or 'unknown'}'. "
                f"Supported formats: {', '.join(SUPPORTED_EXTENSIONS)}"
            )

        if suffix == ".pdf":
            text, links = _read_pdf(target)
        elif suffix == ".docx":
            text, links = _read_docx(target)
        else:
            text, links = _read_text(target)

        if not text.strip():
            raise ValueError(f"No readable text found in résumé: {target.name}")

        return ParsedResume(
            sha256=hashlib.sha256(raw_bytes).hexdigest(),
            text=text.strip(),
            links=tuple(links),
        )
