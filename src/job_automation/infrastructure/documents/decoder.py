"""The text of a résumé (PDF, Word or plain text) from local bytes: no path is read, no provider contacted."""

from __future__ import annotations

import re
import unicodedata
from io import BytesIO
from typing import Any

from pypdf import PageObject, PdfReader
from pypdf.errors import PdfReadError

from job_automation.candidate.domain.privacy import resume_heading, strip_control_glyphs
from job_automation.infrastructure.documents.docx_text import docx_text
from job_automation.shared.errors import DocumentDecodeError

_MAX_URI_LINKS = 50
_MAX_URI_LENGTH = 2048
_HEADER_LINES = 8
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


def _page_text(page: PageObject, *, header: bool) -> str:
    raw = page.extract_text() or ""
    if header:
        try:
            raw = _unglue_header(raw, page.extract_text(extraction_mode="layout") or "")
        except (PdfReadError, KeyError, TypeError, ValueError):
            pass  # optional geometry must not make otherwise readable plain text fail
    cleaned = strip_control_glyphs(raw.replace("\r\n", "\n").replace("\r", "\n"))
    return "\n".join(re.sub(r" {2,}", " ", line) for line in cleaned.split("\n"))


def _deref(obj: Any) -> Any:
    return obj.get_object() if hasattr(obj, "get_object") else obj


def _is_web(link: str) -> bool:
    plain = not any(ch.isspace() or unicodedata.category(ch) in {"Cc", "Cf"} for ch in link)
    return plain and len(link) <= _MAX_URI_LENGTH and link.lower().startswith(("http://", "https://"))


def _page_links(page: PageObject) -> list[str]:
    """The web links a page's annotations carry. A broken annotation never fails a readable page."""
    found: list[str] = []
    try:
        for item in _deref(page.get("/Annots")) or ():
            action = _deref(_deref(item).get("/A")) or {}
            if action.get("/S") == "/URI":
                found.append(str(_deref(action.get("/URI", ""))).strip())
    except (PdfReadError, AttributeError, KeyError, TypeError, ValueError):
        pass
    return [link for link in found if _is_web(link)]


def _is_written_out(uri: str, text: str) -> bool:
    """Whether the page already shows this address in its own words, with or without ``https://www.``."""
    bare = re.sub(r"^https?://(?:www\.)?", "", uri, flags=re.IGNORECASE).rstrip("/")
    return re.search(rf"(?<![\w.-]){re.escape(bare)}/?(?![\w/?#=&%-])", text, re.IGNORECASE) is not None


def _with_links(text: str, uris: list[str]) -> str:
    """The text, then the addresses its links open that it does not show."""
    uris = [uri for uri in uris if not _is_written_out(uri, text)]
    if not uris:
        return text
    link_block = "Links:\n" + "\n".join(list(dict.fromkeys(uris))[:_MAX_URI_LINKS])
    return f"{text}\n\n{link_block}" if text.strip() else link_block


def _docx(raw_bytes: bytes) -> str:
    text, uris = docx_text(raw_bytes)
    return _with_links(strip_control_glyphs(text), [uri for uri in uris if _is_web(uri)])


def _plain(raw_bytes: bytes) -> str:
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = "\0"
    if "\0" in text:  # a picture, an old .doc: not a text file
        raise DocumentDecodeError("resume:unsupported_format")
    return text


class LocalDocumentDecoder:
    def __init__(self, *, max_bytes: int, max_pages: int) -> None:
        self.max_bytes, self.max_pages = max_bytes, max_pages

    def _pdf(self, raw_bytes: bytes) -> str:
        """Every page's text, then the links its annotations carry. An image-only page needs OCR."""
        reader = PdfReader(BytesIO(raw_bytes), strict=True)
        if reader.is_encrypted:
            raise DocumentDecodeError("resume:encrypted_pdf")
        if len(reader.pages) > self.max_pages:
            raise DocumentDecodeError("resume:page_limit")
        pages: list[str] = []
        uris: list[str] = []
        for number, page in enumerate(reader.pages):
            page_text = _page_text(page, header=number == 0)
            links = _page_links(page)
            if not page_text.strip() and not links and len(page.images):
                raise DocumentDecodeError("resume:scanned_pdf_page")
            pages.append(page_text)
            uris += links
        text = _with_links("\n".join(pages), uris)
        if not text.strip():
            raise DocumentDecodeError("resume:scanned_pdf")
        return text

    def decode(self, raw_bytes: bytes) -> str:
        """The text of a PDF, a Word file or a text file, told apart by how the file begins."""
        if not raw_bytes:
            raise DocumentDecodeError("resume:empty")
        if len(raw_bytes) > self.max_bytes:
            raise DocumentDecodeError("resume:byte_limit")
        read = self._pdf if raw_bytes.startswith(b"%PDF-") else _docx if raw_bytes.startswith(b"PK") else _plain
        try:
            text = read(raw_bytes)
        except DocumentDecodeError:
            raise
        except Exception:
            raise DocumentDecodeError("resume:invalid_document") from None
        text = _one_spelling(text)
        if not text.strip():
            raise DocumentDecodeError("resume:empty")
        return text
