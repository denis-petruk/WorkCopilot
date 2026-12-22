"""Domain error base class."""

from __future__ import annotations

import re
import traceback
from pathlib import Path
from types import TracebackType
from typing import Literal

_PACKAGE = Path(__file__).resolve().parents[1]
_FRAME_NAME = re.compile(r"[A-Za-z0-9_<>]{1,64}")


class DomainError(Exception):
    """Base error for domain and infrastructure failures."""


class CandidateInvariantError(DomainError):
    """The requested Candidate state violates a domain invariant."""


class CandidateNotReadyError(DomainError):
    """The Candidate cannot cross a readiness boundary."""


class OwnerNameRequiredError(CandidateNotReadyError):
    """The owner's name could not be read from the résumé with confidence; nothing was sent to a model."""

    def __init__(self) -> None:
        super().__init__("candidate:owner_name_required")


class SendReviewRequiredError(CandidateNotReadyError):
    """The owner checks what will be sent before the first model call. Nothing has been sent.

    ``sent``, ``withheld`` and ``links`` hold résumé text: show them to the owner only, never log them.
    ``links`` says which address each [URL_n] token stands for; later requests can carry the address.
    """

    def __init__(
        self, sent: tuple[str, ...], withheld: tuple[str, ...], links: tuple[str, ...] = (),
        replaced: tuple[str, ...] = (),
    ) -> None:
        super().__init__("candidate:send_review_required")
        self.sent, self.withheld, self.links = sent, withheld, links
        self.replaced = replaced  # profile entries this load reads again, so the owner's changes to them are lost


class SkillCatalogInvariantError(DomainError):
    """The documented skill catalog violates an alias, relation or cycle invariant."""


class StaleRevisionError(DomainError):
    """The caller's Candidate revision is no longer current."""


class CandidateNotFoundError(DomainError):
    """No Candidate matches the operation."""


class SingleActiveCandidateError(DomainError):
    """A different Candidate already occupies the active slot."""


class SchemaVersionMismatchError(DomainError):
    """The persisted schema version cannot be read by this application."""


class PersistenceError(DomainError):
    """A local persistence operation could not be completed."""


class PathTraversalError(PersistenceError):
    """A path failed containment or symlink checks."""


class DocumentDecodeError(DomainError):
    """An imported document could not be decoded safely."""


class EmptyDocumentError(DocumentDecodeError):
    """The document contains no extractable text."""


class UnsupportedMediaTypeError(DocumentDecodeError):
    """The input document format is unsupported."""


class ArtifactSizeLimitError(DocumentDecodeError):
    """The document exceeded a configured import limit."""


class EncryptedDocumentError(DocumentDecodeError):
    """The document requires decryption before import."""


class ScannedDocumentNeedsOCRError(DocumentDecodeError):
    """The document needs OCR before import."""


class ExtractionInvalid(DomainError):
    """The job model output was unusable: ``schema``, ``context_overflow``, ``llm`` or ``empty``."""

    def __init__(self, code: Literal["schema", "context_overflow", "llm", "empty"], raw: str | None = None) -> None:
        super().__init__(f"extraction_invalid:{code}")
        self.code, self.raw = code, raw


_URL = re.compile(r"\bhttps?://\S+", re.IGNORECASE)
_EMAIL = re.compile(r"\S+@\S+\.\S+")


def error_text(exc: BaseException, limit: int = 200) -> str:
    """One line ``Type: message`` that is safe to log: addresses and links are masked, then capped."""
    text = _EMAIL.sub("<email>", _URL.sub("<url>", str(exc)))
    return f"{type(exc).__name__}: {' '.join(text.split())}"[:limit]


def source_frames(tb: TracebackType | None, limit: int = 5) -> tuple[tuple[str, int, str], ...]:
    """Package-relative ``(src path, line, function)`` frames, innermost last; no locals, messages or other paths."""
    frames: list[tuple[str, int, str]] = []
    for frame in traceback.extract_tb(tb):
        try:
            relative = Path(frame.filename).resolve().relative_to(_PACKAGE)
        except (ValueError, OSError):
            continue
        name = frame.name if _FRAME_NAME.fullmatch(frame.name) else "?"
        frames.append((f"src/job_automation/{relative.as_posix()}", frame.lineno or 0, name))
    return tuple(frames[-limit:])
