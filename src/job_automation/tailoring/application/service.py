"""Writes one résumé and letter per job: one draft, the truth check, at most one rewrite of each document."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date

from job_automation.candidate.domain.models import Candidate
from job_automation.jobs.domain.models import Job
from job_automation.shared.llm import LLMError, LLMUnavailable
from job_automation.tailoring.domain.documents import (
    LETTER_FACTS,
    LETTER_WORDS,
    MAX_BULLETS,
    NO_PDF,
    RESUME_RENDERER_VERSION,
    TAILORING_VERSION,
    Document,
    DocumentPair,
    GateOutcome,
    GateResult,
    ResumeParts,
    TailoringError,
    TailoringFacts,
    hard_flags,
    plain,
    render_resume,
    written_part,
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
    unprintable: Callable[[Job, DocumentPair], str] = lambda job, pair: ""
    """Why the two cannot be printed: one of ``NO_PDF``, or nothing."""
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
        asked = (*terms, *self.term_expander(profile, terms))
        wanted = content_words((*asked, *job.asks.requirement_lines, *job.asks.duties))
        evidence = select_evidence(profile, wanted, self.today(), asked)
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

    def _letter(self, work: _Work, answer: str, revision: int, *, last: bool = False) -> tuple[Document, str]:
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
        return Document(kind="letter", revision=revision, text=text, flags=flags, basis=work.basis), "\n".join(feedback)

    def _resume(self, work: _Work, answer: ResumeParts, revision: int) -> Document:
        """The checked résumé. A job without one usable line shows the person's own lines, and the review says so."""
        checked = check_bullets(answer, work.facts, len(work.evidence.positions), work.known)
        lines = list(checked.lines)
        for i, position in enumerate(work.evidence.positions):
            if not lines[i]:
                offered = tuple(fact.text for fact in work.facts if fact.position == i)
                lines[i] = tuple(map(plain, (offered or position.highlights)[:MAX_BULLETS]))
        summary = [s for p in check_prose(answer.summary, work.known).lines for s in p][:2]
        flags = [flag for flag, on in (("bullet_dropped", checked.removed), ("own_words", () in checked.lines)) if on]
        text = render_resume(work.evidence, " ".join(summary), lines)
        return Document(kind="resume", revision=revision, text=text, flags=tuple(flags), basis=work.basis)

    async def gated(self, job: Job) -> GateResult:
        """One draft; a letter that fails its check is written once more. Still failing means the job is skipped."""
        work = self._prepare(job)
        stored = self.repository.latest(job.job_id)
        if stored is not None and stored[1] == work.digest and not self.outdated(stored[0]):
            if not NO_PDF & set(stored[0].resume.flags) and not self.unprintable(job, stored[0]):
                return self._result(stored[0], 0, None)
        draft = await self.port.draft(work.request)
        raw: dict[str, object] = {"draft": draft.model_dump(mode="json")}
        number = 1 + (max(stored[0].resume.revision, stored[0].letter.revision) if stored is not None else 0)
        resume = self._resume(work, draft.resume, number)
        letter, feedback = self._letter(work, draft.letter, number)
        rewrites = len(letter.flags)
        if rewrites:
            try:
                again = str(await self.port.revise(work.request, "letter", letter.text, feedback))
            except LLMUnavailable:
                raise  # an outage is not this posting's fault
            except LLMError:
                pass  # no usable answer: the letter keeps its flag and the job is skipped
            else:
                raw["letter_rewrite"] = again
                letter, _ = self._letter(work, again, number + 1, last=True)
        pair = DocumentPair(job_id=job.job_id, resume=resume, letter=letter)
        if reason := self.unprintable(job, pair):
            pair = pair.model_copy(update={"resume": resume.model_copy(update={"flags": (*resume.flags, reason)})})
        self.repository.save(job.job_id, (pair.resume, pair.letter), work.digest)
        return self._result(pair, rewrites, raw)

    @staticmethod
    def _result(pair: DocumentPair, rewrites: int, raw: dict[str, object] | None) -> GateResult:
        failed = hard_flags((*pair.resume.flags, *pair.letter.flags))
        outcome: GateOutcome = "parked" if failed else "revised" if rewrites else "passed"
        return GateResult(pair, outcome, rewrites, raw)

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
        seen = written_part(current.text) if kind == "resume" else current.text
        answer = await self.port.revise(work.request, kind, seen, feedback)
        if isinstance(answer, str):
            document, _ = self._letter(work, answer, current.revision + 1, last=True)
        else:
            document = self._resume(work, answer, current.revision + 1)
        changed = pair.model_copy(update={kind: document})
        if hard_flags(document.flags) or self.unprintable(job, changed):
            return pair
        self.repository.save(job.job_id, (document,), digest)
        return changed
