"""Fill, inspect, route and submit one posting. Python decides; one model call per page at most, for leftovers."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Literal
from urllib.parse import urlparse

from job_automation.candidate.domain.models import ApplicationProfile, Candidate
from job_automation.candidate.domain.privacy import redact_hard_pii
from job_automation.forms.application.account import AccountService
from job_automation.forms.application.submit import SubmissionGate
from job_automation.forms.domain.fill import (
    MAX_ANSWER_CHARS,
    PageRoute,
    askable,
    expected,
    hard_pii_category,
    route_page,
    stored_value,
)
from job_automation.forms.domain.page import FormField, detect_challenge
from job_automation.forms.domain.profile_answers import (
    PostingContext,
    ProfileFacts,
    Resolution,
    classify_question,
    profile_facts,
    resolve_field,
)
from job_automation.forms.domain.validate import validate_answers
from job_automation.forms.ports import (
    AskField,
    FormAnswerPort,
    FormRequest,
    PagePort,
    ParkStore,
    ProfileWriteError,
    ProfileWriter,
    PronounPrompt,
)
from job_automation.jobs.domain.models import Job
from job_automation.shared.errors import DomainError
from job_automation.shared.llm import LLMError
from job_automation.tailoring.domain.documents import DocumentPair, requirement_terms, select_evidence

MAX_PAGES = 15
MAX_CHANGES = 3
MAX_EMPTY_CALLS = 3  # empty model results per posting before the rest goes to MISSING (D14)
SUMMARY_CHARS = 6_000
Status = Literal["applied", "unconfirmed", "parked", "skipped", "blocked"]
_LETTER = re.compile(r"cover|letter", re.IGNORECASE)


class FormError(DomainError):
    """The posting cannot be filled (no confirmed candidate)."""


@dataclass(frozen=True, slots=True)
class ApplyResult:
    status: Status
    reasons: tuple[str, ...] = ()
    details: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class FormCursor:
    """Where a posting's form stands; `uploaded`/`letter_sent` keep an upload from repeating after a CAPTCHA."""

    job_key: str
    page_index: int
    filled_pages: tuple[int, ...]
    phase: str
    captcha_deadline: str | None
    uploaded: bool = False
    letter_sent: bool = False


@dataclass(frozen=True, slots=True)
class FillStep:
    status: Literal["captcha", "review", "auto_submit", "parked", "skipped", "blocked"]
    cursor: FormCursor
    reasons: tuple[str, ...] = ()
    calls: int = 0  # pages run through `fill_page` in this step
    details: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SubmitStep:
    status: Literal["applied", "unconfirmed", "blocked"]
    reasons: tuple[str, ...] = ()


class FormService:
    def __init__(
        self,
        *,
        port: FormAnswerPort,
        candidate: Callable[[], Candidate | None],
        repository: ParkStore,
        gate: SubmissionGate,
        pause: Callable[[str], Awaitable[bool]],
        review: Callable[[tuple[tuple[str, str], ...]], Awaitable[Literal["submit", "changes"]]],
        account: AccountService | None = None,
        answers: Callable[[str, str], str | None] | None = None,
        term_expander: Callable[[Candidate, Sequence[str]], tuple[str, ...]] | None = None,
        trace: Callable[[str, Mapping[str, str]], None] | None = None,
        pronoun_prompt: PronounPrompt | None = None,
        profile_writer: ProfileWriter | None = None,
    ) -> None:
        self.term_expander, self.trace = term_expander, trace
        self.pronoun_prompt, self.profile_writer = pronoun_prompt, profile_writer
        self._memo: dict[tuple[str, str], dict[str, str]] = {}  # (job id, page fingerprint) -> raw model answers
        self._empty: dict[str, int] = {}  # job id -> empty model results
        self._pronoun_asked: set[str] = set()  # job ids already asked for pronouns (at most once per form)
        self.port, self.candidate, self.repository, self.gate = port, candidate, repository, gate
        self.pause, self.review, self.account, self.answers = pause, review, account, answers

    def _candidate(self) -> Candidate:
        found = self.candidate()
        if found is None:
            raise FormError("forms:no_candidate")
        return found

    def _known(self, candidate: Candidate, job: Job, field: FormField) -> str | None:
        """Confirmed facts first, then a human answer saved for this employer that still fits the field."""
        value = expected(candidate, field)
        if value is None and self.answers is not None:
            value = stored_value(field, self.answers(job.posting.company, field.label))
        return value

    @staticmethod
    def _posting_context(job: Job) -> PostingContext:
        facts = job.posting
        loc = facts.location
        country = loc.country_code if loc and loc.country_code else None
        if country is None and len(facts.remote_country_codes) == 1:
            country = facts.remote_country_codes[0]
        summary = job.description.text[:SUMMARY_CHARS] if job.description else ""
        return PostingContext(
            employer=facts.company, title=facts.title, country=country,
            source=job.canonical_source.provider.capitalize(), summary=summary,
        )  # fmt: skip

    @staticmethod
    def _facts(candidate: Candidate) -> ProfileFacts:
        """No confirmed application profile (nothing but pronouns) means legal answers are parked, never guessed."""
        facts = profile_facts(candidate)
        bare = candidate.application_profile.model_copy(update={"pronouns": None}) == ApplicationProfile()
        return replace(facts, profile_present=not bare)

    @staticmethod
    def _fingerprint(fields: Sequence[FormField]) -> str:
        text = "\x1f".join(f"{f.id}\x1e{f.label}\x1e{'|'.join(f.options)}" for f in fields)
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    async def fill_page(
        self, job: Job, page: PagePort, posting: PostingContext | None = None, *, resume_text: str | None = None
    ) -> PageRoute:
        """Known values, resolver answers, then one model call for what remains; route from what the page holds."""
        candidate = self._candidate()
        posting = posting or self._posting_context(job)
        snapshot = await page.snapshot()
        wanted = {f.id: self._known(candidate, job, f) for f in snapshot.fields if f.kind != "file"}
        for field in snapshot.fields:
            if wanted.get(field.id) is not None and field.value != wanted[field.id]:
                await page.fill(field.id, str(wanted[field.id]))
        for field in snapshot.fields:
            if hard_pii_category(field.label) is not None and self.trace is not None:
                self.trace("form_field_bypass", {"field_id": field.id, "category": "hard_pii"})
        owned: dict[str, Resolution] = {}
        refused: dict[str, str] = {}
        facts = self._facts(candidate)
        pronoun_asked, pre_reasons = 0, set[str]()
        for field in snapshot.fields:
            if field.kind not in ("text", "textarea", "select") or hard_pii_category(field.label) is not None:
                continue
            if wanted.get(field.id) is not None:
                continue
            res = resolve_field(field, facts, posting)
            if (
                res is None
                and facts.pronouns is None
                and classify_question(field.label) == "pronouns"
                and self.pronoun_prompt is not None
                and job.job_id not in self._pronoun_asked
            ):
                self._pronoun_asked.add(job.job_id)
                pronoun_asked += 1
                given = self.pronoun_prompt.ask_pronouns(field.options)
                if given is not None:
                    if self.profile_writer is not None:
                        try:
                            self.profile_writer.save_pronouns(given)
                        except ProfileWriteError:
                            pre_reasons.add("pronoun_persist_failed")
                    facts = replace(facts, pronouns=given)
                    res = resolve_field(field, facts, posting)
            if res is None:
                continue
            owned[field.id] = res
            wanted[field.id] = res.value
            if res.value is not None:
                if field.value != res.value:
                    await page.fill(field.id, res.value)
            elif field.options and res.reason is not None and res.reason.endswith("_option_ambiguous"):
                refused[field.id] = res.reason
        ask = [f for f in snapshot.fields if wanted.get(f.id) is None and f.id not in owned and askable(f)]
        asked_ids = {f.id for f in ask}
        reasons = {r.reason for r in owned.values() if r.reason} | pre_reasons
        calls = accepted = dropped = corrected = 0
        if ask:
            answers, called = await self._model_answers(
                job, candidate, snapshot.fields, ask, asked_ids, posting, reasons, resume_text
            )
            calls = int(called)
            plain: dict[str, str] = {}
            for fid, text in answers.items():
                if fid in asked_ids and text.startswith("ERROR:"):
                    refused[fid] = text[6:]
                else:
                    plain[fid] = text
            checked = validate_answers([*ask, *(f for f in snapshot.fields if f.id in owned)], plain, owned)
            corrected = len(checked.corrected)
            for field in ask:
                value = checked.accepted.get(field.id)
                if value is not None and len(value) <= MAX_ANSWER_CHARS:
                    await page.fill(field.id, value)
                    wanted[field.id] = value
                    accepted += 1
                elif field.id in plain or field.id in refused:
                    dropped += 1
            if called and accepted == 0:
                self._empty[job.job_id] = self._empty.get(job.job_id, 0) + 1
        self._page_trace(
            snapshot.fields, owned, wanted, len(ask), calls, accepted, dropped, corrected, reasons, pronoun_asked
        )
        after = await page.snapshot()
        refilled = False
        for field in after.fields:
            if field.kind != "file" and field.id not in wanted:
                known = self._known(candidate, job, field)
                wanted[field.id] = known
                if known is not None and field.value != known:
                    await page.fill(field.id, known)
                    refilled = True
        return route_page(await page.snapshot() if refilled else after, wanted, refused)

    async def _model_answers(
        self, job: Job, candidate: Candidate, fields: Sequence[FormField], ask: Sequence[FormField],
        asked_ids: set[str], posting: PostingContext, reasons: set[str], resume_text: str | None = None,
    ) -> tuple[dict[str, str], bool]:  # fmt: skip
        """One call per page fingerprint; memoized, capped after repeated empty results, errors keep Python answers."""
        key = (job.job_id, self._fingerprint(fields))
        if key in self._memo:
            reasons.add("memo_hit")
            return self._memo[key], False
        if self._empty.get(job.job_id, 0) >= MAX_EMPTY_CALLS:
            reasons.add("empty_budget")
            return {}, False
        terms = requirement_terms(job.requirements.requirements) if job.requirements else ()
        if self.term_expander is not None:
            terms = self.term_expander(candidate, terms)
        page_fields = tuple(
            AskField(
                id=f.id, label=f.label, kind=f.kind, options=f.options if f.id in asked_ids else (),
                required=f.required, resolved=f.id not in asked_ids,
            )
            for f in fields
            if f.kind != "file" and hard_pii_category(f.label) is None
        )  # fmt: skip
        labels = tuple(f.label for f in page_fields)
        request = FormRequest(
            job_id=job.job_id, title=job.posting.title, company=job.posting.company,
            fields=tuple(
                AskField(id=f.id, label=f.label, kind=f.kind, options=f.options, required=f.required) for f in ask
            ),
            evidence=redact_hard_pii(select_evidence(candidate, terms).model_text())[0],
            page_fields=page_fields,
            resume_text=redact_hard_pii(resume_text or select_evidence(candidate, (*terms, *labels)).model_text())[0],
            posting=posting,
        )  # fmt: skip
        try:
            answers = await self.port.answer(request)
        except LLMError:
            reasons.add("llm_error")
            answers = {}
        self._memo[key] = answers
        return answers, True

    def _page_trace(
        self, fields: Sequence[FormField], owned: Mapping[str, Resolution], wanted: Mapping[str, str | None],
        asked: int, calls: int, accepted: int, dropped: int, corrected: int, reasons: set[str],
        pronoun_asked: int = 0,
    ) -> None:  # fmt: skip
        """One `form_page_answers` event: counts and reason codes only, never a label, option or value."""
        sent = [f for f in fields if f.kind != "file" and hard_pii_category(f.label) is None]
        if self.trace is None or not sent:
            return
        self.trace(
            "form_page_answers",
            {
                "fields": str(len(sent)), "resolved": str(sum(1 for f in sent if wanted.get(f.id) is not None)),
                "owned": str(len(owned)), "asked": str(asked), "calls": str(calls), "accepted": str(accepted),
                "dropped": str(dropped), "option_corrected": str(corrected),
                "pronoun_asked": str(pronoun_asked), "reasons": ",".join(sorted(reasons)),
            },
        )  # fmt: skip

    def _park(self, job: Job, pair: DocumentPair, step: int, reasons: tuple[str, ...]) -> ApplyResult:
        """Keep what Stage 05 needs: posting, document revisions, the open questions and the step to resume at."""
        self.repository.park(
            job.job_id,
            {"reasons": list(reasons), "step": step,
             "documents": {"resume": pair.resume.revision, "letter": pair.letter.revision},
             "questions": [r.partition(":")[2] for r in reasons if r.startswith("MISSING:")]},
        )  # fmt: skip
        return ApplyResult("parked", reasons)

    async def _captcha(self, page: PagePort) -> bool:
        """Whole run frozen for the human; only confirmed site success resumes, anything unclear stays paused."""
        while await self.pause("CAPTCHA"):
            if await page.captcha_status() == "success":
                return True
        return False

    def _stopped(self, job: Job, pair: DocumentPair, cursor: FormCursor, route: PageRoute, calls: int) -> FillStep:
        """A page that cannot continue: skip (nothing kept) or park (what Stage 05 needs)."""
        if route.route == "skip":
            return FillStep("skipped", cursor, route.reasons, calls, route.details)
        self._park(job, pair, cursor.page_index, route.reasons)
        return FillStep("parked", cursor, route.reasons, calls)

    def _final(self, cursor: FormCursor, calls: int) -> FillStep:
        """The last page is filled: owner review when the gate asks for it, else the automatic click."""
        if self.gate.reviewing():
            return FillStep("review", replace(cursor, phase="review"), (), calls)
        return FillStep("auto_submit", replace(cursor, phase="submitting"), (), calls)

    async def fill(
        self,
        page: PagePort,
        job: Job,
        pair: DocumentPair,
        cursor: FormCursor | None,
        *,
        resume_path: str,
        letter_path: str | None = None,
        recheck: bool = False,
    ) -> FillStep:
        """Fill from the cursor until the first CAPTCHA, the final page, or a park/skip; never clicks submit."""
        candidate, calls = self._candidate(), 0
        cur = cursor or FormCursor(job.job_id, 0, (), "open", None)
        if recheck:  # changes requested at the final review: the current page only, once
            return self._routed(job, pair, cur, await self.fill_page(job, page, resume_text=pair.resume.text), 1)
        site = urlparse(job.apply_page).hostname or ""
        filled = list(cur.filled_pages)
        start = cur.page_index + 1 if cur.phase == "captcha" else cur.page_index  # a cleared CAPTCHA used its step
        for step in range(start, MAX_PAGES):
            cur = replace(cur, page_index=step, filled_pages=tuple(filled), phase="filling")
            snapshot = await page.snapshot()
            if detect_challenge(snapshot):
                return FillStep("captcha", replace(cur, phase="captcha"), (), calls)
            if snapshot.auth:
                if self.account is None:
                    return FillStep("skipped", cur, ("ACCOUNT_REQUIRED",), calls)
                access = await self.account.access(site, candidate.personal_info.email or "", page)
                if not access.ok:
                    return FillStep("skipped", cur, (access.reason,), calls)
                continue
            files = [f for f in snapshot.fields if f.kind == "file"]
            letter = next((f for f in files if _LETTER.search(f.label)), None) if letter_path else None
            upload = next((f for f in files if f is not letter), None)  # the résumé never goes to the letter field
            if upload is not None and not cur.uploaded:
                await page.upload(upload.id, resume_path)
                cur = replace(cur, uploaded=True)
            if letter is not None and letter_path and not cur.letter_sent:
                await page.upload(letter.id, letter_path)
                cur = replace(cur, letter_sent=True)
            route = await self.fill_page(job, page, resume_text=pair.resume.text)
            calls += 1
            if route.route != "continue":
                return self._stopped(job, pair, cur, route, calls)
            filled.append(step)
            cur = replace(cur, filled_pages=tuple(filled))
            if (await page.snapshot()).final:
                return self._final(cur, calls)
            await page.advance()
        cur = replace(cur, page_index=MAX_PAGES)
        self._park(job, pair, MAX_PAGES, ("PAGE_LIMIT",))
        return FillStep("parked", cur, ("PAGE_LIMIT",), calls)

    def _routed(self, job: Job, pair: DocumentPair, cursor: FormCursor, route: PageRoute, calls: int) -> FillStep:
        if route.route == "continue":
            return self._final(cursor, calls)
        return self._stopped(job, pair, cursor, route, calls)

    async def submit(self, page: PagePort, cursor: FormCursor) -> SubmitStep:
        """The one click: authorize, persist the attempt, click, confirm. A second call is refused by the gate."""
        if cursor.phase == "submitting":  # set only after the owner approved (or review is off); never loosened here
            self.gate.grant(cursor.job_key)
        if not self.gate.dispatch(cursor.job_key):
            return SubmitStep("blocked", ("NOT_AUTHORIZED",))
        await page.submit()
        if not await page.submitted():
            return SubmitStep("unconfirmed")
        self.gate.confirm(cursor.job_key)
        return SubmitStep("applied")

    async def apply(
        self, job: Job, pair: DocumentPair, page: PagePort, resume_path: str, letter_path: str | None = None
    ) -> ApplyResult:
        """Facade over `fill` and `submit`: the callbacks answer the CAPTCHA pause and the final review."""
        step = await self.fill(page, job, pair, None, resume_path=resume_path, letter_path=letter_path)
        while step.status == "captcha":
            if not await self._captcha(page):
                return self._park(job, pair, step.cursor.page_index, ("CAPTCHA_TIMEOUT",))
            step = await self.fill(page, job, pair, step.cursor, resume_path=resume_path, letter_path=letter_path)
        if step.status == "review":
            for _ in range(MAX_CHANGES + 1):
                rows = tuple((f.label, f.value) for f in (await page.snapshot()).fields if f.kind != "file")
                if await self.review(rows) == "submit":
                    break
                step = await self.fill(  # changes: back to filling, then review again
                    page, job, pair, step.cursor, resume_path=resume_path, letter_path=letter_path, recheck=True
                )
                if step.status != "review":
                    break
            else:
                return self._park(job, pair, step.cursor.page_index, ("REVIEW_LIMIT",))
        if step.status in ("parked", "skipped", "blocked"):
            return ApplyResult(step.status, step.reasons, step.details)
        done = await self.submit(page, replace(step.cursor, phase="submitting"))
        return ApplyResult(done.status, done.reasons)
