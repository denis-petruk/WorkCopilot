"""Fill one posting's form, a single page, and hand it to the owner. Never submits, never guesses."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date

from job_automation.candidate.domain.models import Candidate, home_country
from job_automation.candidate.domain.privacy import redact_hard_pii
from job_automation.forms.domain.fill import (
    as_questions,
    is_sensitive,
    may_ask,
    option_of,
    question_text,
    still_empty,
    takes_several,
    text_refused,
)
from job_automation.forms.domain.page import FormField, PageSnapshot, detect_challenge
from job_automation.forms.domain.pay import is_pay_expectation, pay_amount
from job_automation.forms.domain.profile_answers import (
    candidate_facts,
    code_answer,
    contradicts_the_profile,
    too_many_years,
)
from job_automation.forms.domain.rules import PostingContext, match_option, option_polarity
from job_automation.forms.ports import UNFILLABLE, FormOpenWriterPort, OpenResponseRequest, PageError, PagePort
from job_automation.jobs.domain.models import Job
from job_automation.shared.countries import time_zone
from job_automation.shared.llm import LLMError, LLMUnavailable
from job_automation.tailoring.domain.documents import DocumentPair, without_contact_header

_MOUNT_ROUNDS = 3  # an answer can open another question, and that one another
_POSTING_CHARS = 20_000  # the pay range stands near the end
_ABOUT_PLACE = re.compile(  # the model is told the home city only when a question is about one
    r"\b(?:offices?|hubs?|work ?sites?|locat(?:ed|ions?)|live|reside|based|relocat\w*|commut\w*|time ?zone|"
    r"countr(?:y|ies)|city|region|province|which state|[ecmp]st)\b|state/",
    re.IGNORECASE,
)
_LETTER = re.compile(r"\bcover[\s-]+letter\b", re.IGNORECASE)
_RESUME = re.compile(r"\b(?:r[eé]sum[eé]|cv|curriculum vitae)\b", re.IGNORECASE)
ASSUMED = " (assumed, not confirmed)"
CAPTCHA = "The check that you are human"
LEFT = " → left for you, the app has no answer"


class FormUnusable(Exception):
    """This posting's form cannot be handed over; ``reason`` is a code the run report words for the owner."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def needs_owner(recheck: Sequence[str]) -> bool:
    """Whether the list holds an empty field, an answer nobody confirmed or a CAPTCHA: never sent automatically."""
    return any(item == CAPTCHA or item.endswith((LEFT, ASSUMED)) for item in recheck)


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
    given: dict[str, tuple[FormField, list[str]]] = field(default_factory=dict)  # each question and its answer


def _fields_of(question: FormField, snap: PageSnapshot) -> list[FormField]:
    return [f for f in snap.fields if f.id == question.id or (question.group and f.group == question.group)]


@dataclass(eq=False, repr=False, kw_only=True)  # no repr: the callables close over personal data
class FormService:
    open_writer: FormOpenWriterPort | None = None
    today: Callable[[], date] = date.today
    _last: tuple[OpenResponseRequest, dict[str, str]] | None = None  # a form filled twice gets the same answers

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
            run.wanted |= dict.fromkeys((f.id for f in new), None)
            asked = as_questions(snap.fields)
            for number, question in enumerate(asked):
                if not {f.id for f in new} & {f.id for f in _fields_of(question, snap)}:
                    continue
                if found := code_answer(question, asked[:number], run.candidate, run.posting):
                    typed = await self._put(run, snap, question, [found.value])
                    if not typed and found.otherwise:  # a type-ahead over a fixed list, such as the schools
                        run.left -= {f.id for f in _fields_of(question, snap)}
                        if typed := await self._put(run, snap, question, [found.otherwise]):
                            run.told.append((question_text(question), found.otherwise))
                    if typed and (found.assumed or is_sensitive(question.label)):
                        run.told.append((question_text(question), found.value + (ASSUMED if found.assumed else "")))
            snap = await run.page.snapshot()
        ticked = {f.group for f in snap.fields if f.group and f.value == "true"}
        questions = [q for q in as_questions([
            f for f in snap.fields if run.wanted.get(f.id) is None and f.id not in run.left and f.group not in ticked
        ]) if may_ask(q, run.posting.employer)]
        if questions and self.open_writer is not None and run.resume_text:
            await self._ask(run, self.open_writer, questions, snap)
            snap = await self._refill(run, await run.page.snapshot())
        return snap

    async def _refill(self, run: _Filling, snap: PageSnapshot) -> PageSnapshot:
        """Type again what the page lost: a site may draw its form anew once the résumé has reached it."""
        now, lost = as_questions(snap.fields), False
        for old, chosen in list(run.given.values()):
            same = [q for q in now if q.id == old.id] or [q for q in now if question_text(q) == question_text(old)]
            if len(same) != 1 or chosen == ["false"]:  # two with one name: which is which is not known
                continue
            fields = _fields_of(same[0], snap)
            if all(f.value.strip() in ("", "false") and f.id not in run.left for f in fields):
                await self._put(run, snap, same[0], chosen)
                lost = True
        return await run.page.snapshot() if lost else snap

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

    async def _put(self, run: _Filling, snap: PageSnapshot, question: FormField, chosen: list[str]) -> bool:
        """Type the answer, or tick the button or boxes that say it. False when the page did not take it."""
        targets, value = [question], chosen[0]
        run.given[question.group or question.id] = question, chosen
        if question.group:
            targets = [f for f in _fields_of(question, snap) if option_of(f) in chosen]
            value = "true"
        for target in targets:
            run.wanted[target.id] = value
            await self._type(run, target, value)
        return any(target.id not in run.left for target in targets)

    async def _ask(
        self, run: _Filling, writer: FormOpenWriterPort, questions: list[FormField], snap: PageSnapshot
    ) -> None:
        """One request for everything code left empty; what the model does not know stays empty for the owner."""
        home = run.candidate.personal_info.location
        asks_place = home is not None and any(
            _ABOUT_PLACE.search(q.label) or is_pay_expectation(q.label) for q in questions
        )
        zone = time_zone(home_country(run.candidate.personal_info), (home and home.region) or "")
        request = OpenResponseRequest(
            posting_title=run.job.posting.title,
            company=run.job.posting.company,
            resume_context_redacted=redact_hard_pii(run.resume_text),
            questions=tuple(questions),
            home=", ".join(filter(None, (home.city, home.region, home.country, zone))) if home and asks_place else "",
            posting_text=run.job.text[:_POSTING_CHARS],
            facts=candidate_facts(run.candidate, run.posting),
        )
        if self._last is None or self._last[0] != request:
            try:
                try:
                    drafts = await writer.draft(request)
                except LLMUnavailable:  # busy: an empty form costs the owner more than another wait
                    drafts = await writer.draft(request)
            except LLMError:
                return
            self._last = request, drafts
        drafts = self._last[1]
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
            elif is_pay_expectation(question.label) and not (  # one amount, not a sentence
                text.casefold() in ("yes", "no") and re.match(r"(?:are|is|do)\b", question.label.casefold())
            ):
                text = pay_amount(text)
            if (
                (not text if question.options else text_refused(text, run.candidate))  # an option is the form's words
                or contradicts_the_profile(question.label, text, run.candidate, run.posting)
                or too_many_years(question.label, text, run.candidate, run.posting.today)
            ):
                continue
            if await self._put(run, snap, question, chosen if question.group else [text]):
                run.told.append((question_text(question), "ticked" if text == "true" else text))
