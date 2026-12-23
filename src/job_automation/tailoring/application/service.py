"""Writes one résumé and letter per job: one draft, the truth check, at most one rewrite of the letter."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

from job_automation.candidate.domain.models import Candidate
from job_automation.jobs.domain.models import Job
from job_automation.shared.llm import LLMError, LLMUnavailable
from job_automation.tailoring.domain.documents import (
    LETTER_FACTS,
    LETTER_WORDS,
    MAX_BULLETS,
    Document,
    DocumentPair,
    GateResult,
    ResumeParts,
    TailoringError,
    TailoringFacts,
    plain,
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
from job_automation.tailoring.ports import TailoringPort, TailorInput


@dataclass(frozen=True, slots=True)
class _Work:
    """One job prepared for writing: what the model sees, and what its answer is checked against."""

    job: Job
    request: TailorInput
    evidence: TailoringFacts
    facts: tuple[Fact, ...]
    known: Grounding


@dataclass(kw_only=True, eq=False)
class TailoringService:
    port: TailoringPort
    candidate: Callable[[], Candidate | None]
    today: Callable[[], date] = date.today
    unprintable: Callable[[Job, DocumentPair], str] = lambda job, pair: ""
    """Why the two cannot be printed: one of ``NO_PDF``, or nothing."""

    def prepare(self, job: Job) -> _Work:
        profile = self.candidate()
        if profile is None:
            raise TailoringError("tailoring:missing_inputs")
        wanted = content_words((*requirement_terms(job.asks), *job.asks.requirements, *job.asks.duties))
        evidence = select_evidence(profile, wanted, self.today())
        text, facts = writer_facts(evidence)
        credentials = credential_status(profile, self.today())
        request = TailorInput(
            job_id=job.job_id, posting=posting_text(job), facts=text,
            context=context_block(self.today(), credentials),
        )  # fmt: skip
        return _Work(job, request, evidence, facts, grounding(evidence, credentials))

    def _letter(self, work: _Work, answer: str, *, last: bool = False) -> tuple[Document, str]:
        """The checked letter, and what to tell the writer when it has to be written again. The ``last`` attempt may be
        short: what is there is true, and the owner still reads it."""
        checked = check_prose(answer, work.known, voice=first_person)
        text = letter_text(checked, title=work.job.posting.title, company=work.job.posting.company)
        (low, high), count = LETTER_WORDS, len(text.split())
        enough = checked.backed >= LETTER_FACTS and checked.named and (last or count >= low)
        flags = () if enough and count <= high else ("letter_length",)
        feedback = (
            f"The letter has {count} usable words and needs {low} to {high}, with at least {LETTER_FACTS} sentences "
            "that each retell a fact, one of them naming its employer or project.",
            *(("Removed, because untrue or unproven:", *checked.removed) if checked.removed else ()),
        )
        return Document(text=text, flags=flags), "\n".join(feedback)

    def _resume(self, work: _Work, answer: ResumeParts) -> Document:
        """The checked résumé. A job without one usable line shows the person's own lines, and the review says so."""
        checked = check_bullets(answer, work.facts, len(work.evidence.positions), work.known)
        lines = [
            own or tuple(map(plain, position.highlights[:MAX_BULLETS]))
            for own, position in zip(checked.lines, work.evidence.positions, strict=True)
        ]
        summary = [s for p in check_prose(answer.summary, work.known).lines for s in p][:2]
        flags = [flag for flag, on in (("bullet_dropped", checked.removed), ("own_words", () in checked.lines)) if on]
        return Document(text=render_resume(work.evidence, " ".join(summary), lines), flags=tuple(flags))

    async def gated(self, job: Job) -> GateResult:
        """One draft; a letter that fails its check is written once more. Still failing means the job is skipped."""
        work = self.prepare(job)
        draft = await self.port.draft(work.request)
        resume = self._resume(work, draft.resume)
        letter, feedback = self._letter(work, draft.letter)
        if rewritten := bool(letter.flags):
            try:
                again = await self.port.rewrite_letter(work.request, letter.text, feedback)
                letter, _ = self._letter(work, again, last=True)
            except LLMUnavailable:
                raise  # an outage is not this posting's fault
            except LLMError:
                pass  # no usable answer: the letter keeps its flag and the job is skipped
        pair = DocumentPair(resume=resume, letter=letter)
        if reason := self.unprintable(job, pair):
            pair = pair.model_copy(update={"resume": resume.model_copy(update={"flags": (*resume.flags, reason)})})
        return GateResult(pair, rewritten)
