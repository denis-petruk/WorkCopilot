"""One combined draft per advancing posting, targeted revision, and the review pause before handoff."""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import date
from typing import Literal, Protocol

from pydantic import Field

from job_automation.candidate.models import Candidate
from job_automation.jobs.contracts import Route
from job_automation.jobs.models import DomainModel, Job, JobRequirements
from job_automation.tailoring.documents import (
    CredentialStatus,
    Document,
    DocumentPair,
    Draft,
    Grounding,
    ModelBrief,
    ResumeParts,
    TailoringError,
    TailoringFacts,
    check,
    context_block,
    drop_unsupported,
    ground_bullets,
    posting_brief,
    relevance_words,
    render_resume,
    requirement_terms,
    select_evidence,
)

MAX_REVISIONS = 3
_DIGEST_VERSION = "tailoring-draft-v3"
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

    async def draft(self, request: TailorInput) -> Draft: ...
    async def revise(self, request: TailorInput, kind: Kind, current: str, feedback: str) -> ResumeParts | str: ...


class DocumentRepositoryPort(Protocol):
    def latest(self, job_id: str) -> tuple[DocumentPair, str] | None: ...
    def save(self, job_id: str, docs: tuple[Document, ...], evidence_sha256: str) -> None: ...
    def document_review(self) -> bool: ...
    def set_document_review(self, enabled: bool) -> None: ...


@dataclass(frozen=True, slots=True)
class Decision:
    action: Literal["approve", "revise"]
    kind: Kind = "letter"
    feedback: str = ""


@dataclass(frozen=True, slots=True)
class Delivery:
    pair: DocumentPair
    status: Literal["handed_off", "revision_limit"]


class TailoringService:
    def __init__(
        self,
        *,
        port: TailoringPort,
        repository: DocumentRepositoryPort,
        candidate: Callable[[], Candidate | None],
        today: Callable[[], date] = date.today,
    ) -> None:
        self.port = port
        self.repository = repository
        self.candidate = candidate
        self.today = today

    def _input(self, job: Job) -> tuple[TailorInput, str]:
        found = self.candidate()
        if found is None or job.requirements is None or job.description is None:
            raise TailoringError("tailoring:missing_inputs")
        terms = requirement_terms(job.requirements.requirements)
        reqs = job.requirements.requirements
        evidence = select_evidence(found, relevance_words(reqs))
        brief = evidence.model_brief(posting_brief(job, reqs))
        today = self.today()
        creds = evidence.credential_status(today)
        loc = found.personal_info.location
        place = ", ".join(p for p in ((loc.city, loc.region) if loc else ()) if p) or None
        request = TailorInput(
            job_id=job.job_id, title=job.posting.title, company=job.posting.company,
            description=job.description.text, terms=terms, evidence=evidence, brief=brief,
            context=context_block(today, creds, location=place), grounding=self._grounding(job, evidence, reqs, creds),
        )  # fmt: skip
        payload = request.model_dump_json(exclude={"context"}) + repr(creds)
        return request, _DIGEST_VERSION + payload

    def _grounding(
        self, job: Job, evidence: TailoringFacts, reqs: JobRequirements, creds: tuple[CredentialStatus, ...]
    ) -> Grounding:
        return Grounding(
            allowed=evidence.full_text(),
            terms=frozenset(requirement_terms(reqs)),
            exempt=(job.posting.company, job.posting.title),
            expected=creds,
            company=job.posting.company,
        )

    @staticmethod
    def _required(request: TailorInput) -> Grounding:
        if request.grounding is None:
            raise TailoringError("tailoring:no_grounding")
        return request.grounding

    def _document(
        self, request: TailorInput, kind: Kind, text: str, revision: int, kept: tuple[str, ...] = ()
    ) -> Document:
        flags = tuple(dict.fromkeys((*kept, *check(text, kind=kind, grounding=self._required(request)))))
        return Document(kind=kind, revision=revision, text=text, flags=flags)

    def _resume(self, request: TailorInput, parts: ResumeParts, revision: int) -> Document:
        grounded, kept = ground_bullets(parts, request.brief, request.evidence, self._required(request))
        return self._document(request, "resume", render_resume(request.evidence, grounded), revision, kept)

    def _letter(self, request: TailorInput, text: str, revision: int) -> Document:
        cleaned, kept = drop_unsupported(text.strip(), self._required(request))
        return self._document(request, "letter", cleaned, revision, kept)

    async def tailor(self, job: Job, route: Route) -> DocumentPair | None:
        """Zero calls unless the route is ``advance``; a pair for unchanged inputs is reused."""
        if route != "advance":
            return None
        request, payload = self._input(job)
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        stored = self.repository.latest(job.job_id)
        if stored is not None and stored[1] == digest:
            return stored[0]
        draft = await self.port.draft(request)
        resume = self._resume(request, draft.resume, 1)
        letter = self._letter(request, draft.letter, 1)
        self.repository.save(job.job_id, (resume, letter), digest)
        return DocumentPair(job_id=job.job_id, resume=resume, letter=letter)

    async def revise(self, job: Job, kind: Kind, feedback: str) -> DocumentPair:
        """One call: replace only the flagged document; the other keeps its exact bytes and revision."""
        stored = self.repository.latest(job.job_id)
        if stored is None:
            raise TailoringError("tailoring:no_documents")
        pair, digest = stored
        request, _ = self._input(job)
        current = pair.resume if kind == "resume" else pair.letter
        result = await self.port.revise(request, kind, current.text, feedback)
        if kind == "resume" and isinstance(result, ResumeParts):
            replaced = self._resume(request, result, current.revision + 1)
        elif kind == "letter" and isinstance(result, str):
            replaced = self._letter(request, result, current.revision + 1)
        else:
            raise TailoringError("tailoring:invalid_revision")
        self.repository.save(job.job_id, (replaced,), digest)
        return pair.model_copy(update={kind: replaced})

    async def deliver(
        self,
        items: Iterable[tuple[Job, Route]],
        review: Callable[[DocumentPair], Awaitable[Decision]],
        handoff: Callable[[DocumentPair], None],
    ) -> list[Delivery]:
        """Sequential: with review on, the next posting does not start until this one is approved or capped."""
        outcomes: list[Delivery] = []
        for job, route in items:
            pair = await self.tailor(job, route)
            if pair is None:
                continue
            approved = False
            reviewing = self.repository.document_review()
            for attempt in range(MAX_REVISIONS + 1):
                decision = await review(pair) if reviewing else Decision("approve")
                if decision.action == "approve":
                    approved = True
                    break
                if attempt < MAX_REVISIONS:
                    pair = await self.revise(job, decision.kind, decision.feedback)
            if approved:
                handoff(pair)
            outcomes.append(Delivery(pair, "handed_off" if approved else "revision_limit"))
        return outcomes
