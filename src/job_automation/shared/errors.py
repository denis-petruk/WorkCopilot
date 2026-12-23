"""Domain error base class."""

from __future__ import annotations

import re
from pathlib import Path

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

    ``sent`` and ``withheld`` hold résumé text: show them to the owner only, never log them.
    """

    def __init__(
        self, sent: tuple[str, ...], withheld: tuple[str, ...], releasable: tuple[str, ...] = ()
    ) -> None:
        super().__init__("candidate:send_review_required")
        self.sent, self.withheld = sent, withheld
        self.releasable = releasable  # withheld lines the owner may let go


class SkillCatalogInvariantError(DomainError):
    """The documented skill catalog violates an alias, relation or cycle invariant."""


class StaleRevisionError(DomainError):
    """The caller's Candidate revision is no longer current."""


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
    """The model's reading of a posting was unusable twice."""
