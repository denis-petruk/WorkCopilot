"""Tailoring ports: the writer model, the document store and what one writing request carries."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

from job_automation.tailoring.domain.documents import Document, DocumentPair, Draft, ResumeParts

Kind = Literal["resume", "letter"]


@dataclass(frozen=True, slots=True)
class TailorInput:
    """Everything the writer sees of one job: no contact details and no internal ids."""

    job_id: str  # names the request in traces, never in the prompt
    posting: str
    facts: str
    context: str


class TailoringPort(Protocol):
    """Model adapter. ``revise`` receives only the flagged document and returns only its replacement."""

    async def draft(self, request: TailorInput) -> Draft: ...
    async def revise(self, request: TailorInput, kind: Kind, current: str, feedback: str) -> ResumeParts | str: ...


class DocumentRepositoryPort(Protocol):
    def latest(self, job_id: str) -> tuple[DocumentPair, str] | None: ...
    def save(self, job_id: str, docs: tuple[Document, ...], evidence_sha256: str) -> None: ...
