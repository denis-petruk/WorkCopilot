"""Domain error base class."""

from __future__ import annotations

from typing import Literal


class DomainError(Exception):
    """Base error for domain and infrastructure failures."""


class CandidateInvariantError(DomainError):
    """The requested Candidate state violates a domain invariant."""


class CandidateNotReadyError(DomainError):
    """The Candidate cannot cross a readiness boundary."""


class HardPIIBlockedError(DomainError):
    """A sensitive question must be handled locally."""

    needs_human = True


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
    """The job model output was unusable: ``schema``, ``llm`` or ``empty``; ``raw`` is the model answer if any."""

    def __init__(self, code: Literal["schema", "llm", "empty"], raw: str | None = None) -> None:
        super().__init__(f"extraction_invalid:{code}")
        self.code, self.raw = code, raw
