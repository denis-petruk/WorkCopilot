"""Decode local résumé bytes without reading a path or contacting a provider."""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
from pathlib import PurePosixPath
from zipfile import ZipFile

from docx import Document
from docx.document import Document as DocumentObject
from docx.table import Table, _Cell
from docx.text.paragraph import Paragraph
from pypdf import PdfReader

from job_automation.candidate.intake_contracts import DecodedDocument
from job_automation.shared.errors import (
    ArtifactSizeLimitError,
    DocumentDecodeError,
    EmptyDocumentError,
    EncryptedDocumentError,
    ScannedDocumentNeedsOCRError,
    UnsupportedMediaTypeError,
)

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


class LocalDocumentDecoder:
    def __init__(self, *, max_bytes: int, max_pages: int) -> None:
        if max_bytes < 1 or max_pages < 1:
            raise ValueError("decode limits must be positive")
        self.max_bytes = max_bytes
        self.max_pages = max_pages

    def decode(self, raw_bytes: bytes, *, filename: str, media_type: str | None = None) -> DecodedDocument:
        if not raw_bytes:
            raise EmptyDocumentError("resume:empty")
        if len(raw_bytes) > self.max_bytes:
            raise ArtifactSizeLimitError("resume:byte_limit")
        name = PurePosixPath(filename.replace("\\", "/")).name
        if any(ord(char) < 32 for char in name):
            raise UnsupportedMediaTypeError("resume:invalid_filename")
        ext = PurePosixPath(name).suffix.lower().removeprefix(".")
        detected_type = _MEDIA_TYPES.get(ext)
        if detected_type is None or (
            media_type is not None
            and media_type.split(";")[0].strip().lower()
            not in {
                detected_type,
                "application/octet-stream",
                "text/plain" if ext == "md" else detected_type,
            }
        ):
            raise UnsupportedMediaTypeError("resume:unsupported_format")
        try:
            if ext == "pdf":
                reader = PdfReader(BytesIO(raw_bytes), strict=True)
                if reader.is_encrypted:
                    raise EncryptedDocumentError("resume:encrypted_pdf")
                if len(reader.pages) > self.max_pages:
                    raise ArtifactSizeLimitError("resume:page_limit")
                pages: list[str] = []
                for page in reader.pages:
                    page_text = page.extract_text() or ""
                    if not page_text.strip() and len(page.images):
                        raise ScannedDocumentNeedsOCRError("resume:scanned_pdf_page")
                    pages.append(page_text)
                text = "\n".join(pages)
                if not text.strip():
                    raise ScannedDocumentNeedsOCRError("resume:scanned_pdf")
            elif ext == "docx":
                with ZipFile(BytesIO(raw_bytes)) as archive:
                    if sum(info.file_size for info in archive.infolist()) > self.max_bytes * 8:
                        raise ArtifactSizeLimitError("resume:expanded_docx_limit")
                text = _docx_text(Document(BytesIO(raw_bytes)))
            else:
                text = raw_bytes.decode("utf-8-sig")
        except DocumentDecodeError:
            raise
        except Exception:
            raise DocumentDecodeError("resume:invalid_document") from None
        if not text.strip():
            raise EmptyDocumentError("resume:empty")
        return DecodedDocument(text, ext, detected_type, sha256(raw_bytes).hexdigest(), name)
