"""One combined draft per advancing posting, targeted revision, and the review pause before handoff."""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Final, Literal

from job_automation.candidate.domain.models import Candidate
from job_automation.jobs.domain.models import Job, JobRequirements, Route
from job_automation.tailoring.domain.documents import (
    RESUME_RENDERER_VERSION,
    TAILORING_VERSION,
    CredentialStatus,
    Document,
    DocumentPair,
    Draft,
    Grounding,
    ResumeParts,
    TailoringError,
    TailoringFacts,
    brief_words,
    check,
    context_block,
    count_dropped_bullets,
    drop_unsupported,
    ground_bullets,
    posting_brief,
    profile_text,
    relevance_words,
    render_resume,
    requirement_terms,
    select_evidence,
    tools_in,
)
from job_automation.tailoring.ports import DocumentRepositoryPort, Kind, TailoringPort, TailorInput

MAX_REVISIONS = 3
_DIGEST_VERSION: Final = TAILORING_VERSION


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
        term_expander: Callable[[Candidate, Sequence[str]], tuple[str, ...]] | None = None,
        term_kin: Callable[[Iterable[str]], Mapping[str, frozenset[str]]] | None = None,
    ) -> None:
        self.term_expander = term_expander
        self.term_kin = term_kin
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
        extra = self.term_expander(found, terms) if self.term_expander else ()
        evidence = select_evidence(found, (*relevance_words(reqs), *extra))
        brief = evidence.model_brief(
            posting_brief(job, reqs), terms=frozenset((*terms, *extra)), words=brief_words(job, reqs)
        )
        today = self.today()
        creds = evidence.credential_status(today)
        loc = found.personal_info.location
        place = ", ".join(p for p in ((loc.city, loc.region) if loc else ()) if p) or None
        request = TailorInput(
            job_id=job.job_id, title=job.posting.title, company=job.posting.company,
            description=job.description.text, terms=terms, evidence=evidence, brief=brief,
            context=context_block(today, creds, location=place),
            grounding=self._grounding(job, found, evidence, reqs, creds),
        )  # fmt: skip
        payload = request.model_dump_json(exclude={"context"}) + repr(creds)
        return request, f"{_DIGEST_VERSION}|{RESUME_RENDERER_VERSION}|" + payload

    def _grounding(
        self,
        job: Job,
        found: Candidate,
        evidence: TailoringFacts,
        reqs: JobRequirements,
        creds: tuple[CredentialStatus, ...],
    ) -> Grounding:
        terms = frozenset(requirement_terms(reqs))
        profile = profile_text(found)
        names = (*(s.name for s in found.skills), *terms, *tools_in(evidence.full_text() + "\n" + profile, terms))
        kin = self.term_kin(names) if self.term_kin else {}
        return Grounding(
            allowed=evidence.full_text() + "\n" + profile,
            terms=terms,
            exempt=(job.posting.company, job.posting.title),
            expected=creds,
            company=job.posting.company,
            kin=kin,
        )

    @staticmethod
    def _bullet_meta(request: TailorInput) -> Callable[[object], Mapping[str, int]]:
        """Post-response count of bullets the grounding rule will drop, for the writer trace record."""

        def meta(result: object) -> Mapping[str, int]:
            parts = result.resume if isinstance(result, Draft) else result
            if not isinstance(parts, ResumeParts) or request.grounding is None:
                return {}
            return {
                "bullets_dropped": count_dropped_bullets(parts, request.brief, request.evidence, request.grounding)
            }

        return meta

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
        draft = await self.port.draft(request, result_meta=self._bullet_meta(request))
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
        hook = self._bullet_meta(request) if kind == "resume" else None
        result = await self.port.revise(request, kind, current.text, feedback, result_meta=hook)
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
