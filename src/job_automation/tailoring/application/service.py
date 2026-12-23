"""Writes one résumé and letter per job: one draft, the truth check, at most one rewrite of each document."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Literal

from job_automation.candidate.domain.models import Candidate
from job_automation.jobs.domain.models import Job
from job_automation.shared.llm import LLMError, LLMUnavailable
from job_automation.tailoring.domain.documents import (
    LETTER_WORDS,
    RESUME_RENDERER_VERSION,
    SHORTEST_LETTER,
    TAILORING_VERSION,
    Document,
    DocumentPair,
    GateOutcome,
    GateResult,
    ResumeParts,
    TailoringError,
    TailoringFacts,
    hard_flags,
    render_resume,
)
from job_automation.tailoring.domain.evidence import (
    Fact,
    content_words,
    context_block,
    credential_status,
    posting_text,
    requirement_terms,
    select_evidence,
    writer_facts,
)
from job_automation.tailoring.domain.truth import (
    Grounding,
    check_bullets,
    check_prose,
    first_person,
    grounding,
    letter_text,
)
from job_automation.tailoring.ports import DocumentRepositoryPort, Kind, TailoringPort, TailorInput


@dataclass(frozen=True, slots=True)
class Decision:
    action: Literal["approve", "revise", "skip"]
    kind: Kind = "letter"
    feedback: str = ""


@dataclass(frozen=True, slots=True)
class _Work:
    """One job prepared for writing: what the model sees, and what its answer is checked against."""

    job: Job
    request: TailorInput
    evidence: TailoringFacts
    facts: tuple[Fact, ...]
    known: Grounding
    basis: str
    digest: str


@dataclass(kw_only=True, eq=False)
class TailoringService:
    port: TailoringPort
    repository: DocumentRepositoryPort
    candidate: Callable[[], Candidate | None]
    today: Callable[[], date] = date.today
    term_expander: Callable[[Candidate, Sequence[str]], tuple[str, ...]] = lambda candidate, terms: ()
    term_kin: Callable[[Iterable[str]], Mapping[str, frozenset[str]]] = lambda names: {}

    def _profile(self) -> Candidate:
        found = self.candidate()
        if found is None:
            raise TailoringError("tailoring:missing_inputs")
        return found

    def outdated(self, pair: DocumentPair) -> bool:
        """Written before the owner last checked the résumé: it may hold lines kept back since, so no model sees it."""
        basis = self._profile().review_stamp
        return pair.resume.basis != basis or pair.letter.basis != basis

    def _prepare(self, job: Job) -> _Work:
        profile = self._profile()
        if job.requirements is None:
            raise TailoringError("tailoring:missing_inputs")
        reqs = job.requirements.requirements
        terms = requirement_terms(reqs)
        wanted = content_words(
            (*terms, *self.term_expander(profile, terms), *job.asks.requirement_lines, *job.asks.duties)
        )
        evidence = select_evidence(profile, wanted)
        text, facts = writer_facts(evidence, wanted)
        credentials = credential_status(profile, self.today())
        request = TailorInput(
            job_id=job.job_id, posting=posting_text(job, reqs), facts=text,
            context=context_block(self.today(), credentials),
        )  # fmt: skip
        inputs = (TAILORING_VERSION, RESUME_RENDERER_VERSION, evidence, credentials, request.posting, text)
        return _Work(
            job=job, request=request, evidence=evidence, facts=facts,
            known=grounding(evidence, terms, self.term_kin, credentials), basis=profile.review_stamp,
            digest=hashlib.sha256(repr(inputs).encode("utf-8")).hexdigest(),
        )  # fmt: skip

    def _document(
        self, work: _Work, answer: ResumeParts | str, revision: int, *, last: bool = False
    ) -> tuple[Document, str]:
        """The checked document, and what to tell the writer when it has to be written again. A ``last`` attempt may
        be short, or leave an older job without lines: what is there is true, and the owner still reads it."""
        kind: Kind = "letter" if isinstance(answer, str) else "resume"
        if isinstance(answer, str):
            checked = check_prose(answer, work.known, voice=first_person)
            text = letter_text(checked, title=work.job.posting.title, company=work.job.posting.company)
            count, high = len(text.split()), LETTER_WORDS[1]
            low = SHORTEST_LETTER if last else LETTER_WORDS[0]
            failed = () if low <= count <= high else ("letter_length",)
            problem = f"The letter has {count} usable words and needs {low} to {high}."
            removed = checked.removed
            flags = failed
        else:
            work_lines = check_bullets(answer, work.facts, len(work.evidence.positions), work.known)
            summary = check_prose(answer.summary, work.known)
            text = render_resume(work.evidence, " ".join(s for p in summary.lines for s in p), work_lines.lines)
            needed = work_lines.lines[:1] if last else work_lines.lines
            empty = [f"P{i}" for i, own in enumerate(needed, 1) if not own]
            failed = ("unsupported_work",) if empty else ()
            problem = f"No usable line for {', '.join(empty)}. Each needs one that only restates a fact of its own."
            removed = (*work_lines.removed, *summary.removed)
            flags = (*failed, *(("bullet_dropped",) if work_lines.removed else ()))
        document = Document(kind=kind, revision=revision, text=text, flags=flags, basis=work.basis)
        return document, "\n".join((problem, *(("Removed, because untrue or unproven:", *removed) if removed else ())))

    async def gated(self, job: Job) -> GateResult:
        """One draft; a document that fails its check is written once more. Still failing means the job is skipped."""
        work = self._prepare(job)
        stored = self.repository.latest(job.job_id)
        if stored is not None and stored[1] == work.digest and not self.outdated(stored[0]):
            return self._result(stored[0], 0, None)
        draft = await self.port.draft(work.request)
        raw: dict[str, object] = {"draft": draft.model_dump(mode="json")}
        number = 1 + (max(stored[0].resume.revision, stored[0].letter.revision) if stored is not None else 0)
        done: dict[Kind, Document] = {}
        rewrites = 0
        answers: tuple[tuple[Kind, ResumeParts | str], ...] = (("resume", draft.resume), ("letter", draft.letter))
        for kind, answer in answers:
            document, feedback = self._document(work, answer, number)
            if hard_flags(document.flags):
                rewrites += 1
                try:
                    again = await self.port.revise(work.request, kind, document.text, feedback)
                except LLMUnavailable:
                    raise  # an outage is not this posting's fault
                except LLMError:
                    pass  # no usable answer: the document keeps its flag and the job is skipped
                else:
                    raw[f"{kind}_rewrite"] = again if isinstance(again, str) else again.model_dump(mode="json")
                    document, _ = self._document(work, again, number + 1, last=True)
            done[kind] = document
        pair = DocumentPair(job_id=job.job_id, resume=done["resume"], letter=done["letter"])
        self.repository.save(job.job_id, (pair.resume, pair.letter), work.digest)
        return self._result(pair, rewrites, raw)

    @staticmethod
    def _result(pair: DocumentPair, rewrites: int, raw: dict[str, object] | None) -> GateResult:
        failed = hard_flags((*pair.resume.flags, *pair.letter.flags))
        outcome: GateOutcome = "parked" if failed else "revised" if rewrites else "passed"
        return GateResult(pair, outcome, rewrites, raw)

    async def rewrite_outdated(self, job: Job) -> DocumentPair | None:
        """Both documents written again from the reviewed profile, when the stored ones are outdated."""
        stored = self.repository.latest(job.job_id)
        return (await self.gated(job)).pair if stored is not None and self.outdated(stored[0]) else None

    async def revise(self, job: Job, kind: Kind, feedback: str) -> DocumentPair:
        """The owner's rewrite: one call for one document. An answer that fails the check changes nothing."""
        stored = self.repository.latest(job.job_id)
        if stored is None:
            raise TailoringError("tailoring:no_documents")
        pair, digest = stored
        if self.outdated(pair):
            raise TailoringError("tailoring:documents_outdated")
        work = self._prepare(job)
        current = pair.resume if kind == "resume" else pair.letter
        answer = await self.port.revise(work.request, kind, current.text, feedback)
        document, _ = self._document(work, answer, current.revision + 1, last=True)
        if hard_flags(document.flags):
            return pair
        self.repository.save(job.job_id, (document,), digest)
        return pair.model_copy(update={kind: document})
