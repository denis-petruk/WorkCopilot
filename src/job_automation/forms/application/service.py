"""Fill one posting's form, a single page, and hand it to the owner. Never submits, never guesses."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

from job_automation.candidate.domain.models import Candidate
from job_automation.candidate.domain.privacy import redact_hard_pii
from job_automation.forms.domain.fill import (
    is_legal_fact,
    is_sensitive,
    may_ask,
    question_text,
    still_empty,
    takes_several,
    text_refused,
)
from job_automation.forms.domain.page import FormField, PageSnapshot, detect_challenge
from job_automation.forms.domain.pay import is_pay_expectation, pay_amount
from job_automation.forms.domain.profile_answers import (
    PostingContext,
    candidate_facts,
    confirmed_rights,
    contradicts_the_profile,
    match_option,
    option_polarity,
    page_answers,
    too_many_years,
)
from job_automation.forms.ports import UNFILLABLE, FormOpenWriterPort, OpenResponseRequest, PageError, PagePort
from job_automation.jobs.domain.models import Job
from job_automation.shared.llm import LLMError
from job_automation.tailoring.domain.documents import DocumentPair, without_contact_header

_MOUNT_ROUNDS = 3  # an answer can open another question, and that one another
_POSTING_CHARS = 20_000  # the pay range stands near the end
_ABOUT_PLACE = re.compile(  # the model is told the home city only when a question is about one
    r"\b(?:offices?|hubs?|work ?sites?|locat(?:ed|ions?)|live|reside|based|relocat\w*|commut\w*|time ?zone|"
    r"countr(?:y|ies)|city|region|province|which state)\b|state/",
    re.IGNORECASE,
)
_LETTER = re.compile(r"\bcover[\s-]+letter\b", re.IGNORECASE)
_RESUME = re.compile(r"\b(?:r[eé]sum[eé]|cv|curriculum vitae)\b", re.IGNORECASE)
CAPTCHA = "The check that you are human"


class FormUnusable(Exception):
    """This posting's form cannot be handed over; ``reason`` is a code the run report words for the owner."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass
class _Filling:
    """One form in progress: the posting on the open page and what is already uploaded."""

    page: PagePort
    job: Job
    candidate: Candidate
    posting: PostingContext
    resume_text: str
    files: dict[str, str]  # "resume" / "letter" -> path, removed once uploaded
    told: list[tuple[str, str]] = field(default_factory=list)  # question, answer: for the owner to check
    wanted: dict[str, str | None] = field(default_factory=dict)  # this page: what was put in each field
    left: set[str] = field(default_factory=set)  # this page: fields that refused their value


def _option(button: FormField) -> str:
    return button.label.rpartition(" — ")[2]


def _questions(fields: list[FormField]) -> list[FormField]:
    """The fields as questions: the buttons of a radio group become one, with their texts as its options."""
    asked: dict[str, FormField] = {}
    for item in fields:
        if not item.group:
            asked[item.id] = item
        elif item.group not in asked:
            offered = tuple(_option(f) for f in fields if f.group == item.group)
            asked[item.group] = item.model_copy(update={"label": question_text(item), "options": offered})
    return list(asked.values())


@dataclass(eq=False, repr=False, kw_only=True)  # no repr: the callables close over personal data
class FormService:
    open_writer: FormOpenWriterPort | None = None
    today: Callable[[], date] = date.today

    async def fill(
        self, page: PagePort, job: Job, pair: DocumentPair, candidate: Candidate, *, resume: str, letter: str,
        tell: Callable[[str, str], None] = lambda asked, given: None,
    ) -> tuple[str, ...]:
        """Returns what the owner still has to complete before Submit.

        Raises FormUnusable or PageError when there is nothing to hand over.
        """
        text = without_contact_header(pair.resume.text)
        posting = PostingContext(job.posting.company, job.posting.country, self.today())
        run = _Filling(page, job, candidate, posting, text, {"resume": resume, "letter": letter})
        snap = await page.snapshot()
        if snap.auth:  # the app holds no site accounts: a sign-in page is left untouched
            raise FormUnusable("ACCOUNT_REQUIRED")
        if detect_challenge(snap) and not snap.fields:
            raise FormUnusable("CAPTCHA_BLOCKED")
        snap = await self._fill_page(run, snap)
        # what binds the owner comes first
        for asked, given in sorted(run.told, key=lambda said: not is_sensitive(" ".join(said))):
            tell(asked, given)
        todo = still_empty(snap.fields, run.wanted, run.left)
        return (*todo, CAPTCHA) if detect_challenge(snap) else todo  # the owner passes the check, then submits

    async def _fill_page(self, run: _Filling, snap: PageSnapshot) -> PageSnapshot:
        try:
            snap = await self._upload(run, snap)
        except PageError as exc:  # a site may draw its form anew right after loading
            if exc.code != "field_missing":
                raise
            snap = await self._upload(run, await run.page.snapshot())
        for _ in range(_MOUNT_ROUNDS):
            new = [f for f in snap.fields if f.kind != "file" and f.id not in run.wanted]
            if not new:
                break
            answers = page_answers(snap.fields, run.candidate, run.posting)
            for item in new:
                run.wanted[item.id] = answers[item.id]
                await self._type(run, item, answers[item.id])
                if (given := answers[item.id]) and item.id not in run.left and "signature" in item.label.casefold():
                    run.told.append((question_text(item), given))
            snap = await run.page.snapshot()
        ticked = {f.group for f in snap.fields if f.group and f.value == "true"}
        questions = [q for q in _questions([
            f for f in snap.fields if run.wanted.get(f.id) is None and f.id not in run.left and f.group not in ticked
        ]) if may_ask(q) and (
            not is_legal_fact(q.label) or confirmed_rights(q.label, run.candidate, run.posting, snap.fields)
        )]
        if questions and self.open_writer is not None and run.resume_text:
            await self._ask(run, self.open_writer, questions, snap)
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
                await run.page.upload(found[0].id, run.files[name])
                del run.files[name]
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
            if exc.code not in UNFILLABLE:
                raise
            run.left.add(item.id)

    async def _ask(
        self, run: _Filling, writer: FormOpenWriterPort, questions: list[FormField], snap: PageSnapshot
    ) -> None:
        """One request for everything code left empty; what the model does not know stays empty for the owner."""
        home = run.candidate.personal_info.location
        asks_place = home is not None and any(
            _ABOUT_PLACE.search(q.label) or is_pay_expectation(q.label) for q in questions
        )
        request = OpenResponseRequest(
            posting_title=run.job.posting.title,
            company=run.job.posting.company,
            resume_context_redacted=redact_hard_pii(run.resume_text),
            questions=tuple(questions),
            home=", ".join(filter(None, (home.city, home.region, home.country))) if home and asks_place else "",
            posting_text=run.job.text[:_POSTING_CHARS],
            facts=candidate_facts(run.candidate, run.posting),
        )
        try:
            drafts = await writer.draft(request)
        except LLMError:
            return
        for question in questions:
            text = drafts.get(question.id, "").strip()
            chosen = [text]
            if takes_several(question):
                found = (match_option(line.strip(" -•"), question.options) for line in text.splitlines())
                chosen = list(dict.fromkeys(filter(None, found)))
                if {"affirmative", "negative"} <= {option_polarity(option) for option in chosen}:
                    chosen = []  # "yes" and "no" at once say nothing
                text = ", ".join(chosen)
            elif question.options:
                chosen = [text := match_option(text, question.options) or ""]
            elif question.kind == "checkbox":  # a lone box: ticked or left alone
                text = "true" if text.casefold() in ("true", "yes") else ""
            elif is_pay_expectation(question.label):  # one amount, not a sentence
                text = pay_amount(text)
            if (
                text_refused(text, run.candidate)
                or contradicts_the_profile(question.label, text, run.candidate, run.posting, snap.fields)
                or too_many_years(question.label, text, run.candidate, run.posting.today)
            ):
                continue
            targets, value = [question], text
            if question.group:  # one question: its button, or each box that applies, is ticked
                targets = [f for f in snap.fields if f.group == question.group and _option(f) in chosen]
                value = "true"
            for target in targets:
                run.wanted[target.id] = value
                await self._type(run, target, value)
            if any(target.id not in run.left for target in targets):
                run.told.append((question_text(question), "ticked" if text == "true" else text))
