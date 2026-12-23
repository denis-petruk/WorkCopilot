"""Fill one posting's form up to the page only the owner can finish. Never submits, never guesses."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from job_automation.candidate.domain.models import Candidate
from job_automation.candidate.domain.privacy import redact_hard_pii
from job_automation.forms.domain.fill import may_draft, still_empty, text_refused
from job_automation.forms.domain.page import FormField, PageSnapshot, detect_challenge, strip_untrusted_fences
from job_automation.forms.domain.profile_answers import PostingContext, page_answers
from job_automation.forms.ports import UNFILLABLE, FormOpenWriterPort, OpenResponseRequest, PageError, PagePort
from job_automation.jobs.domain.models import Job, JobPostingFacts
from job_automation.shared.llm import LLMError
from job_automation.shared.threads import in_thread
from job_automation.tailoring.domain.documents import DocumentPair, without_contact_header

FORM_VERSION = "form-v2"
MAX_PAGES = 15
_STUCK_AFTER = 2  # the same page came back this often after Next
_MOUNT_ROUNDS = 3  # an answer can open another question, and that one another
_LETTER = re.compile(r"\bcover[\s-]+letter\b", re.IGNORECASE)
_RESUME = re.compile(r"\b(?:r[eé]sum[eé]|cv|curriculum vitae)\b", re.IGNORECASE)
LATER_PAGES = "Later pages were not checked and may hold legal questions: check every one before you click Submit"
CAPTCHA = "The check that you are human"


class FormUnusable(Exception):
    """This posting's form cannot be handed over; ``reason`` is a code the run report words for the owner."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def posting_country(facts: JobPostingFacts) -> str | None:
    """The one country the posting is for, or None when it names none or several."""
    if facts.location and facts.location.country_code:
        return facts.location.country_code
    return facts.remote_country_codes[0] if len(facts.remote_country_codes) == 1 else None


@dataclass
class _Filling:
    """One form in progress: the posting on the open page and what is already uploaded."""

    page: PagePort
    job: Job
    candidate: Candidate
    posting: PostingContext
    resume_text: str
    files: dict[str, str]  # "resume" / "letter" -> path, removed once uploaded
    wanted: dict[str, str | None] = field(default_factory=dict)  # this page: what was put in each field
    left: set[str] = field(default_factory=set)  # this page: fields that refused their value


def _signature(snap: PageSnapshot) -> tuple[object, ...]:
    return snap.url, snap.step_signature, snap.final, frozenset((f.id, f.kind, f.label) for f in snap.fields)


@dataclass(eq=False, repr=False, kw_only=True)  # no repr: the callables close over personal data
class FormService:
    answers: Callable[[str, str], str | None] = lambda scope, label: None  # the owner's saved general answers
    open_writer: FormOpenWriterPort | None = None

    async def fill(
        self, page: PagePort, job: Job, pair: DocumentPair, candidate: Candidate, *, resume: str, letter: str
    ) -> tuple[str, ...]:
        """Fill page by page and stop where the owner takes over: at Submit, or at the first page that needs them.

        Returns what the owner still has to complete there. Raises FormUnusable or PageError when there is
        nothing to hand over.
        """
        text = without_contact_header(pair.resume.text)
        if pair.resume.basis != candidate.review_stamp:  # written before the last résumé check: never sent
            text = ""
        posting = PostingContext(
            job.posting.company, posting_country(job.posting), job.canonical_source.provider.capitalize()
        )
        run = _Filling(page, job, candidate, posting, text, {"resume": resume, "letter": letter})
        previous, repeats = None, 0
        for _ in range(MAX_PAGES):
            snap = await self._usable_page(page)
            repeats = repeats + 1 if _signature(snap) == previous else 0
            previous = _signature(snap)
            if repeats >= _STUCK_AFTER:
                raise FormUnusable("FORM_STUCK")
            snap = await self._fill_page(run, snap)
            todo = still_empty(snap.fields, run.wanted, run.left)
            if detect_challenge(snap):  # the owner passes the check, then submits
                todo = (*todo, CAPTCHA)
            if snap.final:
                return todo
            if todo:  # never past a page with an empty required question
                return (*todo, LATER_PAGES)
            await page.advance()
        raise FormUnusable("PAGE_LIMIT")

    @staticmethod
    async def _usable_page(page: PagePort) -> PageSnapshot:
        snap = await page.snapshot()
        if snap.auth:  # the app holds no site accounts: a sign-in page is left untouched
            raise FormUnusable("ACCOUNT_REQUIRED")
        if detect_challenge(snap) and not snap.fields:
            raise FormUnusable("CAPTCHA_BLOCKED")
        return snap

    async def _fill_page(self, run: _Filling, snap: PageSnapshot) -> PageSnapshot:
        run.wanted, run.left = {}, set()
        snap = await self._upload(run, snap)
        for _ in range(_MOUNT_ROUNDS):
            new = [f for f in snap.fields if f.kind != "file" and f.id not in run.wanted]
            if not new:
                break
            answers = page_answers(snap.fields, run.candidate, run.posting, self.answers)
            for item in new:
                run.wanted[item.id] = answers[item.id]
                await self._type(run, item, answers[item.id])
            snap = await run.page.snapshot()
        questions = [f for f in snap.fields if may_draft(f) and run.wanted.get(f.id) is None and f.id not in run.left]
        if questions and self.open_writer is not None and run.resume_text:
            await self._draft(run, self.open_writer, questions)
            snap = await run.page.snapshot()
        return snap

    @staticmethod
    async def _upload(run: _Filling, snap: PageSnapshot) -> PageSnapshot:
        """Attach each document once, to the one box that asks for it."""
        boxes = [f for f in snap.fields if f.kind == "file"]
        letters = [f for f in boxes if _LETTER.search(f.label)]
        resumes = [f for f in boxes if f not in letters and _RESUME.search(f.label)]
        sent = False
        for name, found in (("resume", resumes), ("letter", letters)):
            if len(found) == 1 and name in run.files:
                await run.page.upload(found[0].id, run.files.pop(name))
                sent = True
        return await run.page.snapshot() if sent else snap  # a site may fill fields from the résumé

    @staticmethod
    async def _type(run: _Filling, item: FormField, value: str | None) -> None:
        """Fill one field; a control that cannot take the value is the owner's to do."""
        if value is None or item.value == value:
            return
        try:
            await run.page.fill(item.id, value)
        except PageError as exc:
            if exc.code in UNFILLABLE:
                run.left.add(item.id)
                return
            exc.label, exc.kind = item.label, item.kind  # for the run diary, never the value
            raise

    async def _draft(self, run: _Filling, writer: FormOpenWriterPort, questions: list[FormField]) -> None:
        """One writer call for the page's open questions; what it cannot answer stays empty for the owner."""
        request = OpenResponseRequest(
            posting_title=strip_untrusted_fences(run.job.posting.title),
            company=strip_untrusted_fences(run.job.posting.company),
            resume_context_redacted=strip_untrusted_fences(redact_hard_pii(run.resume_text)[0]),
            questions=tuple(q.model_copy(update={"label": strip_untrusted_fences(q.label)}) for q in questions),
        )
        try:
            drafts = await in_thread(lambda: writer.draft(request))
        except LLMError:
            return
        for question in questions:
            text = drafts.get(question.id, "").strip()
            if not text_refused(text, run.candidate):
                run.wanted[question.id] = text
                await self._type(run, question, text)
