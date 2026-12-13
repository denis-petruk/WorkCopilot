"""Tailoring ports: the model adapter and document repository contracts and the request DTO."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Literal, Protocol

from pydantic import Field

from job_automation.jobs.domain.models import DomainModel
from job_automation.tailoring.domain.documents import (
    Document,
    DocumentPair,
    Draft,
    Grounding,
    ModelBrief,
    ResumeParts,
    TailoringFacts,
)

Kind = Literal["resume", "letter"]


class TailorInput(DomainModel):
    job_id: str
    title: str
    company: str
    description: str
    terms: tuple[str, ...]
    evidence: TailoringFacts
    context: str = ""
    grounding: Grounding | None = Field(default=None, exclude=True)
    brief: ModelBrief | None = None


class TailoringPort(Protocol):
    """Model adapter. ``revise`` receives only the flagged document and returns only its replacement."""

    async def draft(
        self, request: TailorInput, *, result_meta: Callable[[object], Mapping[str, int]] | None = None
    ) -> Draft: ...
    async def revise(
        self, request: TailorInput, kind: Kind, current: str, feedback: str, *,
        result_meta: Callable[[object], Mapping[str, int]] | None = None,
    ) -> ResumeParts | str: ...  # fmt: skip


class DocumentRepositoryPort(Protocol):
    def latest(self, job_id: str) -> tuple[DocumentPair, str] | None: ...
    def save(self, job_id: str, docs: tuple[Document, ...], evidence_sha256: str) -> None: ...
    def document_review(self) -> bool: ...
    def set_document_review(self, enabled: bool) -> None: ...
