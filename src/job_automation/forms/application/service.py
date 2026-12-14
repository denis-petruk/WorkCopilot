"""Fill, inspect, route and submit one posting. Python decides; one model call per page at most, for leftovers."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Literal
from urllib.parse import urlparse

from job_automation.candidate.domain.models import Candidate
from job_automation.candidate.domain.privacy import redact_hard_pii
from job_automation.forms.application.account import AccountService
from job_automation.forms.application.submit import SubmissionGate
from job_automation.forms.domain.fill import (
    PageRoute,
    askable,
    expected,
    hard_pii_category,
    route_page,
    stored_value,
    valid_answer,
)
from job_automation.forms.domain.page import FormField, detect_challenge
from job_automation.forms.ports import AskField, FormAnswerPort, FormRequest, PagePort, ParkStore
from job_automation.jobs.domain.models import Job
from job_automation.shared.errors import DomainError
from job_automation.tailoring.domain.documents import DocumentPair, requirement_terms, select_evidence

MAX_PAGES = 15
MAX_CHANGES = 3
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
    ) -> None:
        self.term_expander, self.trace = term_expander, trace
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

    async def fill_page(self, job: Job, page: PagePort) -> PageRoute:
        """Known values first, read back; leftovers in one call; then route from what the page actually holds."""
        candidate = self._candidate()
        snapshot = await page.snapshot()
        wanted = {f.id: self._known(candidate, job, f) for f in snapshot.fields if f.kind != "file"}
        for field in snapshot.fields:
            if wanted.get(field.id) is not None and field.value != wanted[field.id]:
                await page.fill(field.id, str(wanted[field.id]))
        for field in snapshot.fields:
            if hard_pii_category(field.label) is not None and self.trace is not None:
                self.trace("form_field_bypass", {"field_id": field.id, "category": "hard_pii"})
        ask = [f for f in snapshot.fields if wanted.get(f.id) is None and askable(f)]  # askable excludes hard_pii
        refused: dict[str, str] = {}
        if ask:
            terms = requirement_terms(job.requirements.requirements) if job.requirements else ()
            if self.term_expander is not None:
                terms = self.term_expander(candidate, terms)
            request = FormRequest(
                job_id=job.job_id, title=job.posting.title, company=job.posting.company,
                fields=tuple(AskField(id=f.id, label=f.label, kind=f.kind, options=f.options) for f in ask),
                evidence=redact_hard_pii(select_evidence(candidate, terms).model_text())[0],
            )  # fmt: skip
            answers = await self.port.answer(request)
            for field in ask:
                if answers.get(field.id, "").startswith("ERROR:"):
                    refused[field.id] = answers[field.id][6:]
                    continue
                value = valid_answer(field, answers.get(field.id))
                if value is not None:
                    await page.fill(field.id, value)
                    wanted[field.id] = value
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
            return self._routed(job, pair, cur, await self.fill_page(job, page), 1)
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
            route = await self.fill_page(job, page)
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
