"""One combined draft per advancing posting, targeted revision, and the review pause before handoff."""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from typing import Final, Literal

from job_automation.candidate.domain.models import Candidate
from job_automation.jobs.domain.models import DomainModel, Job, JobRequirements, Route
from job_automation.shared.llm import LLMError, LLMUnavailable
from job_automation.tailoring.domain.documents import (
    LETTER_WORDS,
    MAX_HIGHLIGHTS,
    RESUME_RENDERER_VERSION,
    TAILORING_VERSION,
    BulletDrop,
    CredentialStatus,
    Document,
    DocumentPair,
    Draft,
    FactBullet,
    GateOutcome,
    GateResult,
    Grounding,
    PositionBullets,
    ResumeParts,
    TailoringError,
    TailoringFacts,
    WriterRaw,
    brief_words,
    check,
    context_block,
    count_dropped_bullets,
    cross_check,
    gate_feedback,
    ground_bullets,
    grounding_entities,
    hard_flags,
    has_word,
    letter_delta_feedback,
    posting_brief,
    profile_text,
    relevance_words,
    render_resume,
    requirement_terms,
    select_evidence,
    tools_in,
    writer_prose,
)
from job_automation.tailoring.domain.repair import assemble_letter, repair_summary
from job_automation.tailoring.ports import DocumentRepositoryPort, Kind, TailoringPort, TailorInput

MAX_REVISIONS = 3
FALLBACK_RESUME: Final = "fallback_master_resume"
FALLBACK_NO_LETTER: Final = "fallback_no_letter"
_DIGEST_VERSION: Final = TAILORING_VERSION
_DRAFT_REVISION: Final = 1  # a draft that no automatic or user revision has replaced yet


def _feedback(kind: Kind, document: Document) -> str:
    """Targeted revision text: a letter_length flag names the word delta; every other hard flag its template."""
    lines = []
    for flag in hard_flags(document.flags):
        if flag == "letter_length" and kind == "letter":
            lines.append(letter_delta_feedback(len(document.text.split()), LETTER_WORDS[0], LETTER_WORDS[1]))
        else:
            lines.append(gate_feedback((flag,)))
    return "\n".join(lines)


def _plain(value: DomainModel) -> Mapping[str, object]:
    """JSON-plain mapping of a model result as returned (writer_raw.json)."""
    return value.model_dump(mode="json")


def _stated_skills(reqs: JobRequirements, posting: str) -> tuple[str, ...]:
    """Skill names the posting itself uses, required ones first, for the letter to quote."""
    groups = sorted(reqs.professional, key=lambda g: g.importance != "required")
    return tuple(dict.fromkeys(t.name for g in groups for t in g.terms if has_word(t.name, posting)))


@dataclass(frozen=True, slots=True)
class Decision:
    action: Literal["approve", "revise", "skip"]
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

    def _basis(self) -> str:
        found = self.candidate()
        if found is None:
            raise TailoringError("tailoring:missing_inputs")
        return found.review_stamp

    def outdated(self, pair: DocumentPair) -> bool:
        """Written before the owner last checked the résumé, or nobody can tell."""
        basis = self._basis()
        return pair.resume.basis != basis or pair.letter.basis != basis

    def check_current(self, document: Document) -> None:
        """Old text may hold lines the owner has since kept back: it is never sent to a model."""
        if document.basis != self._basis():
            raise TailoringError("tailoring:documents_outdated")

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
        request = TailorInput(
            job_id=job.job_id, title=job.posting.title, company=job.posting.company,
            description=job.description.text, terms=terms, evidence=evidence, brief=brief,
            context=context_block(today, creds),
            grounding=self._grounding(job, found, evidence, reqs, creds, today),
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
        today: date | None = None,
    ) -> Grounding:
        terms = frozenset(requirement_terms(reqs))
        profile = profile_text(found)
        names = (*(s.name for s in found.skills), *terms, *tools_in(evidence.full_text() + "\n" + profile, terms))
        kin = self.term_kin(names) if self.term_kin else {}
        employers, positions, projects = grounding_entities(found)
        assert job.description is not None  # _input raises tailoring:missing_inputs first
        return Grounding(
            allowed=evidence.full_text() + "\n" + profile,
            terms=terms,
            exempt=(job.posting.company, job.posting.title),
            expected=creds,
            company=job.posting.company,
            kin=kin,
            employers=employers,
            positions=positions,
            projects=projects,
            posting=job.description.text,
            today=today,
            asks=_stated_skills(reqs, job.description.text),
        )

    @staticmethod
    def _with_consistency(pair: DocumentPair) -> DocumentPair:
        """Recompute letter/résumé consistency from the final résumé text (D12); a stale flag is cleared."""
        kept = tuple(f for f in pair.letter.flags if f != "letter_resume_mismatch")
        flags = tuple(dict.fromkeys((*kept, *cross_check(pair.letter.text, pair.resume.text))))
        letter = pair.letter.model_copy(update={"flags": flags})
        return pair.model_copy(update={"letter": letter})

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
        return Document(kind=kind, revision=revision, text=text, flags=flags, basis=self._basis())

    def _resume(self, request: TailorInput, parts: ResumeParts, revision: int) -> tuple[Document, tuple[str, ...]]:
        """The résumé document plus every grounding reason (one per drop; the document's flags are deduplicated)."""
        grounding = self._required(request)
        fallback = request.evidence.summary if request.evidence else ""
        summary = repair_summary(writer_prose(parts.summary), grounding, fallback=fallback)
        parts = parts.model_copy(update={"summary": summary})
        grounded, kept = ground_bullets(parts, request.brief, request.evidence, grounding)
        if printed := [b.text for p in grounded.positions for b in p.bullets]:
            grounded = grounded.model_copy(
                update={"summary": repair_summary(summary, grounding, fallback=fallback, bullets=printed)}
            )
        return self._document(request, "resume", render_resume(request.evidence, grounded), revision, kept), kept

    def _letter(self, request: TailorInput, text: str, revision: int) -> Document:
        cleaned, kept = assemble_letter(
            writer_prose(text).strip(), self._required(request), request.evidence, title=request.title
        )
        return self._document(request, "letter", cleaned, revision, kept)

    async def _draft(self, job: Job) -> tuple[DocumentPair, WriterRaw | None, int]:
        """The pair for unchanged inputs is reused (raw is None); otherwise one draft call. Also facts_dropped."""
        request, payload = self._input(job)
        dropped = request.brief.facts_dropped if request.brief is not None else 0
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        stored = self.repository.latest(job.job_id)
        outdated = stored is not None and self.outdated(stored[0])
        if stored is not None and stored[1] == digest and not outdated:
            return self._with_consistency(stored[0]), None, dropped
        draft = await self.port.draft(request, result_meta=self._bullet_meta(request))
        top = 0 if stored is None else max(stored[0].resume.revision, stored[0].letter.revision)
        number = top + 1 if outdated or top > _DRAFT_REVISION else _DRAFT_REVISION  # the newest file wins
        resume, reasons = self._resume(request, draft.resume, number)
        letter = self._letter(request, draft.letter, number)
        self.repository.save(job.job_id, (resume, letter), digest)
        drops = tuple(
            BulletDrop(position="", index=i, reason="bullet_dropped" if r == "bullet_dropped" else "position_fallback")
            for i, r in enumerate(r for r in reasons if r in ("bullet_dropped", "position_fallback"))
        )
        raw = WriterRaw(draft=_plain(draft), revision=None, bullet_drops=drops)
        return self._with_consistency(DocumentPair(job_id=job.job_id, resume=resume, letter=letter)), raw, dropped

    async def tailor(self, job: Job, route: Route) -> DocumentPair | None:
        """Zero calls unless the route is ``advance``; a pair for unchanged inputs is reused."""
        if route != "advance":
            return None
        return (await self._draft(job))[0]

    async def gated(self, job: Job) -> GateResult:
        """A10-R30: one targeted revision for hard flags; a hard flag that survives parks the posting."""
        pair, raw, dropped = await self._draft(job)
        hard = hard_flags((*pair.resume.flags, *pair.letter.flags))
        if not hard:
            return self._result(pair, "passed", (), 0, raw, dropped)
        unrevised = pair.resume.revision == _DRAFT_REVISION and pair.letter.revision == _DRAFT_REVISION
        fresh = raw is not None or unrevised
        if not fresh:
            return self._result(pair, "parked", hard, 0, raw, dropped)
        kind: Kind = "letter" if hard_flags(pair.letter.flags) else "resume"
        target = pair.letter if kind == "letter" else pair.resume
        try:
            pair, revision = await self._revise(job, kind, _feedback(kind, target))
        except LLMUnavailable:
            raise  # an outage is not this posting's fault: nothing is parked
        except (TailoringError, LLMError):
            return self._result(pair, "parked", hard, 1, raw, dropped)
        if raw is not None:
            raw = replace(raw, revision=revision)
        left = hard_flags((*pair.resume.flags, *pair.letter.flags))
        return self._result(pair, "parked" if left else "revised", left, 1, raw, dropped)

    @staticmethod
    def _result(
        pair: DocumentPair,
        outcome: GateOutcome,
        hard: tuple[str, ...],
        calls: int,
        raw: WriterRaw | None,
        facts_dropped: int,
    ) -> GateResult:
        return GateResult(
            pair=pair, outcome=outcome, resume_flags=pair.resume.flags, letter_flags=pair.letter.flags,
            hard=hard, gate_calls=calls, raw=raw, facts_dropped=facts_dropped,
        )  # fmt: skip

    def fallback(self, job: Job, pair: DocumentPair | None) -> DocumentPair:
        """45e: the master résumé rendered by code from confirmed facts, with no model text.

        The letter stays only when it passed the gate; otherwise there is none. Both cases are flagged.
        """
        found = self.candidate()
        if found is None:
            raise TailoringError("tailoring:missing_inputs")
        _, payload = self._input(job)
        evidence = select_evidence(found, ())  # no posting terms: the profile's own order
        positions = tuple(
            PositionBullets(
                position_id=p.position_id,
                bullets=tuple(FactBullet(fact_id="", text=h) for h in p.highlights[:MAX_HIGHLIGHTS]),
            )
            for p in evidence.positions
        )
        stored = self.repository.latest(job.job_id)
        base = pair or (stored[0] if stored is not None else None)
        resume = Document(
            kind="resume", revision=base.resume.revision + 1 if base else _DRAFT_REVISION,
            text=render_resume(evidence, ResumeParts(summary=evidence.summary, positions=positions)),
            flags=(FALLBACK_RESUME,), basis=found.review_stamp,
        )  # fmt: skip
        if pair is not None and not hard_flags(pair.letter.flags) and pair.letter.basis == found.review_stamp:
            letter = pair.letter
            replaced: tuple[Document, ...] = (resume,)
        else:
            revision = base.letter.revision + 1 if base else _DRAFT_REVISION
            letter = Document(
                kind="letter", revision=revision, text="", flags=(FALLBACK_NO_LETTER,), basis=found.review_stamp
            )
            replaced = (resume, letter)
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        self.repository.save(job.job_id, replaced, digest)
        return self._with_consistency(DocumentPair(job_id=job.job_id, resume=resume, letter=letter))

    async def rewrite_outdated(self, job: Job) -> DocumentPair | None:
        """Both documents written again from the reviewed profile, when the stored ones are outdated."""
        stored = self.repository.latest(job.job_id)
        if stored is None or not self.outdated(stored[0]):
            return None
        return (await self._draft(job))[0]

    async def revise(self, job: Job, kind: Kind, feedback: str) -> DocumentPair:
        """One call: replace only the flagged document; the other keeps its exact bytes and revision."""
        return (await self._revise(job, kind, feedback))[0]

    async def _revise(self, job: Job, kind: Kind, feedback: str) -> tuple[DocumentPair, Mapping[str, object]]:
        stored = self.repository.latest(job.job_id)
        if stored is None:
            raise TailoringError("tailoring:no_documents")
        pair, digest = stored
        request, _ = self._input(job)
        current = pair.resume if kind == "resume" else pair.letter
        self.check_current(current)
        hook = self._bullet_meta(request) if kind == "resume" else None
        result = await self.port.revise(request, kind, current.text, feedback, result_meta=hook)
        raw: Mapping[str, object]
        if kind == "resume" and isinstance(result, ResumeParts):
            replaced, _ = self._resume(request, result, current.revision + 1)
            raw = _plain(result)
        elif kind == "letter" and isinstance(result, str):
            replaced = self._letter(request, result, current.revision + 1)
            raw = {"letter": result}
        else:
            raise TailoringError("tailoring:invalid_revision")
        self.repository.save(job.job_id, (replaced,), digest)
        return self._with_consistency(pair.model_copy(update={kind: replaced})), raw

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
                if decision.action == "skip":
                    break
                if decision.action == "approve":
                    approved = True
                    break
                if attempt < MAX_REVISIONS:
                    pair = await self.revise(job, decision.kind, decision.feedback)
            if approved:
                handoff(pair)
            outcomes.append(Delivery(pair, "handed_off" if approved else "revision_limit"))
        return outcomes
