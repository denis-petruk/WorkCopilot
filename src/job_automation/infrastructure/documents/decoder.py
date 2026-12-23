"""Decode local résumé bytes without reading a path or contacting a provider."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Mapping
from hashlib import sha256
from io import BytesIO
from pathlib import PurePosixPath
from typing import Any
from zipfile import ZipFile

from docx import Document
from docx.document import Document as DocumentObject
from docx.table import Table, _Cell
from docx.text.paragraph import Paragraph
from pypdf import PageObject, PdfReader
from pypdf.errors import PdfReadError

from job_automation.candidate.domain.intake import DecodedDocument
from job_automation.candidate.domain.privacy import resume_heading
from job_automation.shared.errors import (
    ArtifactSizeLimitError,
    DocumentDecodeError,
    EmptyDocumentError,
    EncryptedDocumentError,
    ScannedDocumentNeedsOCRError,
    UnsupportedMediaTypeError,
)

_MAX_PDF_URI_LINKS = 50
_MAX_PDF_URI_LENGTH = 2048
_HEADER_LINES = 8
_PDF_CONTROL_OR_PUA = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ue000-\uf8ff\U000f0000-\U0010ffff]")


# Another drawing of the same character: full-width, bold "mathematical", no-break. Not "™" or "²".
_SAME_CHARACTER = ("<wide>", "<narrow>", "<font>", "<noBreak>", "<small>")


def _one_spelling(text: str) -> str:
    """Each character in its plain form and nothing invisible, so a rule or a mask cannot miss what a person reads."""
    plain = "".join(
        unicodedata.normalize("NFKC", char)
        if unicodedata.decomposition(char).startswith(_SAME_CHARACTER) or "\ufb00" <= char <= "\ufb06" else char
        for char in re.sub(r"\r\n?|[\v\f\x85\u2028\u2029]", "\n", text) if unicodedata.category(char) != "Cf"
    )
    return unicodedata.normalize("NFC", re.sub(r"[^\S\n\t]", " ", plain)).replace("\u2010", "-")


def _strip_pdf_control_glyphs(text: str) -> str:
    """Strip DEL, C0 controls (except \\n and \\t), and PUA glyphs; collapse run-on spaces per line."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = _PDF_CONTROL_OR_PUA.sub("", normalized)
    return "\n".join(re.sub(r" {2,}", " ", line) for line in cleaned.split("\n"))


def _restore_winansi_bullets(raw: str, layout: str) -> str:
    """Join only WinAnsi list lines whose ordered words and hanging indent agree in both PDF views."""
    plain = raw.split("\n")
    laid_out = layout.split("\n")
    plain_rows = [(i, line) for i, line in enumerate(plain) if line.strip()]
    layout_rows = [(i, line) for i, line in enumerate(laid_out) if line.strip()]
    if [" ".join(line.split()) for _, line in plain_rows] != [" ".join(line.split()) for _, line in layout_rows]:
        return raw
    merged: set[int] = set()
    for row, ((index, text), (layout_index, line)) in enumerate(zip(plain_rows, layout_rows, strict=True)):
        body = text.lstrip()
        if not body.startswith("\x7f "):
            continue
        indent = len(line) - len(line.lstrip(" "))
        next_indent = None
        parts = [body[2:].strip()]
        for next_row in range(row + 1, len(plain_rows)):
            following_index, following = plain_rows[next_row]
            next_layout_index, next_line = layout_rows[next_row]
            depth = len(next_line) - len(next_line.lstrip(" "))
            if (
                next_layout_index != layout_index + 1 or not 2 <= depth - indent <= 4
                or next_indent is not None and depth != next_indent
                or following.lstrip().startswith("\x7f")
            ):
                break
            parts.append(following.strip())
            merged.add(following_index)
            layout_index, next_indent = next_layout_index, depth
        plain[index] = "• " + " ".join(parts)
    return "\n".join(line for i, line in enumerate(plain) if i not in merged)


def _split_cells(line: str, cells: list[str]) -> list[str]:
    """``line`` as the layout cells it is made of, or unchanged when it is not exactly several of them."""
    pieces: list[str] = []
    start = 0
    while line[start:].strip():
        for cell in cells:
            if found := re.compile(r"\s*" + r"\s*".join(map(re.escape, cell))).match(line, start):
                pieces.append(found[0].strip())
                start = found.end()
                break
        else:
            return [line]
    return pieces if len(pieces) > 1 else [line]


def _unglue_header(raw: str, layout: str) -> str:
    """pypdf joins separate header blocks ("NameToronto, ON", or two columns on one line); the layout view keeps
    them apart, so the first lines are split where they are exactly several layout cells."""
    found = {"".join(cell.split()) for line in layout.split("\n") for cell in re.split(r"\s{8,}", line)}
    cells = sorted(found - {""}, key=len, reverse=True)
    lines = raw.split("\n")
    end = next((i for i, line in enumerate(lines[:_HEADER_LINES]) if resume_heading(line)), _HEADER_LINES)
    head = [piece for line in lines[:end] for piece in _split_cells(line, cells)]
    return "\n".join(head + lines[end:])


def _with_layout(page: PageObject, raw: str, repair: Callable[[str, str], str]) -> str:
    try:
        return repair(raw, page.extract_text(extraction_mode="layout") or "")
    except (PdfReadError, KeyError, TypeError, ValueError):
        return raw  # Optional geometry must not make otherwise readable plain text fail.


def _extract_pdf_text(page: PageObject, *, header: bool = False) -> str:
    verified_del_count = 0

    def count_winansi(text: str, _cm: list[float], _tm: list[float], font: Any, _size: float) -> None:
        nonlocal verified_del_count
        if (
            isinstance(font, Mapping)
            and font.get("/Subtype") == "/Type1"
            and font.get("/Encoding") == "/WinAnsiEncoding"
            and font.get("/ToUnicode") is None
        ):
            # PDF 32000-1 Annex D maps otherwise-unused WinAnsi slots to /bullet, including 0x7f.
            verified_del_count += text.count("\x7f")

    raw = page.extract_text(visitor_text=count_winansi) or ""
    if verified_del_count and verified_del_count == raw.count("\x7f"):
        raw = _with_layout(page, raw, _restore_winansi_bullets)
    if header:
        raw = _with_layout(page, raw, _unglue_header)
    return _strip_pdf_control_glyphs(raw)


_MEDIA_TYPES = {
    "txt": "text/plain",
    "md": "text/markdown",
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


def _docx_text(container: DocumentObject | _Cell) -> str:
    parts: list[str] = []
    for item in container.iter_inner_content():
        if isinstance(item, Paragraph):
            parts.append(item.text)
        elif isinstance(item, Table):
            parts.extend("\t".join(_docx_text(cell) for cell in row.cells) for row in item.rows)
    return "\n".join(parts)


def _media_type(name: str, ext: str, declared: str | None) -> str:
    """The type the extension says, refused when the name or the declared type disagree with it."""
    if any(ord(char) < 32 for char in name):
        raise UnsupportedMediaTypeError("resume:invalid_filename")
    detected = _MEDIA_TYPES.get(ext)
    accepted = {detected, "application/octet-stream", "text/plain" if ext == "md" else detected}
    if detected is None or (declared is not None and declared.split(";")[0].strip().lower() not in accepted):
        raise UnsupportedMediaTypeError("resume:unsupported_format")
    return detected


def _deref(obj: Any) -> Any:
    return obj.get_object() if hasattr(obj, "get_object") else obj


def _page_links(page: PageObject) -> list[str]:
    """The web links a page's annotations carry. A broken annotation never fails a readable page."""
    found: list[str] = []
    try:
        for item in _deref(page.get("/Annots")) or ():
            action = _deref(_deref(item).get("/A")) or {}
            link = str(_deref(action.get("/URI", ""))).strip() if action.get("/S") == "/URI" else ""
            plain = not any(ch.isspace() or unicodedata.category(ch) in {"Cc", "Cf"} for ch in link)
            if plain and len(link) <= _MAX_PDF_URI_LENGTH and link.lower().startswith(("http://", "https://")):
                found.append(link)
    except (PdfReadError, AttributeError, KeyError, TypeError, ValueError):
        pass
    return found


def _is_written_out(uri: str, text: str) -> bool:
    """Whether the page already shows this address in its own words, with or without ``https://www.``."""
    bare = re.sub(r"^https?://(?:www\.)?", "", uri, flags=re.IGNORECASE).rstrip("/")
    return re.search(rf"(?<![\w.-]){re.escape(bare)}/?(?![\w/?#=&%-])", text, re.IGNORECASE) is not None


class LocalDocumentDecoder:
    def __init__(self, *, max_bytes: int, max_pages: int) -> None:
        if max_bytes < 1 or max_pages < 1:
            raise ValueError("decode limits must be positive")
        self.max_bytes = max_bytes
        self.max_pages = max_pages

    def _pdf(self, raw_bytes: bytes) -> str:
        """Every page's text, then the links its annotations carry. An image-only page needs OCR."""
        reader = PdfReader(BytesIO(raw_bytes), strict=True)
        if reader.is_encrypted:
            raise EncryptedDocumentError("resume:encrypted_pdf")
        if len(reader.pages) > self.max_pages:
            raise ArtifactSizeLimitError("resume:page_limit")
        pages: list[str] = []
        uris: list[str] = []
        for number, page in enumerate(reader.pages):
            page_text = _extract_pdf_text(page, header=number == 0)
            links = _page_links(page)
            if not page_text.strip() and not links and len(page.images):
                raise ScannedDocumentNeedsOCRError("resume:scanned_pdf_page")
            pages.append(page_text)
            uris += links
        text = "\n".join(pages)
        uris = [uri for uri in uris if not _is_written_out(uri, text)]
        if uris:
            link_block = "Links:\n" + "\n".join(list(dict.fromkeys(uris))[:_MAX_PDF_URI_LINKS])
            text = f"{text}\n\n{link_block}" if text.strip() else link_block
        if not text.strip():
            raise ScannedDocumentNeedsOCRError("resume:scanned_pdf")
        return text

    def _docx(self, raw_bytes: bytes) -> str:
        with ZipFile(BytesIO(raw_bytes)) as archive:
            if sum(info.file_size for info in archive.infolist()) > self.max_bytes * 8:
                raise ArtifactSizeLimitError("resume:expanded_docx_limit")
        return _docx_text(Document(BytesIO(raw_bytes)))

    def decode(self, raw_bytes: bytes, *, filename: str, media_type: str | None = None) -> DecodedDocument:
        if not raw_bytes:
            raise EmptyDocumentError("resume:empty")
        if len(raw_bytes) > self.max_bytes:
            raise ArtifactSizeLimitError("resume:byte_limit")
        name = PurePosixPath(filename.replace("\\", "/")).name
        ext = PurePosixPath(name).suffix.lower().removeprefix(".")
        detected_type = _media_type(name, ext, media_type)
        try:
            if ext == "pdf":
                text = self._pdf(raw_bytes)
            elif ext == "docx":
                text = self._docx(raw_bytes)
            else:
                text = raw_bytes.decode("utf-8-sig")
        except DocumentDecodeError:
            raise
        except Exception:
            raise DocumentDecodeError("resume:invalid_document") from None
        text = _one_spelling(text)
        if not text.strip():
            raise EmptyDocumentError("resume:empty")
        return DecodedDocument(text, ext, detected_type, sha256(raw_bytes).hexdigest(), name)
