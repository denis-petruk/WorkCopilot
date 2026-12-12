"""Fill, inspect, route and submit one posting. Python decides; one model call per page at most, for leftovers."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal, Protocol
from urllib.parse import urlparse

from job_automation.candidate.models import Candidate
from job_automation.forms.account import AccountService
from job_automation.forms.fill import PageRoute, askable, expected, route_page, stored_value, valid_answer
from job_automation.forms.page import FieldKind, FormField, PagePort, detect_challenge
from job_automation.forms.submit import SubmissionGate
from job_automation.jobs.models import DomainModel, Job
from job_automation.shared.errors import DomainError
from job_automation.tailoring.documents import DocumentPair, requirement_terms, select_evidence

MAX_PAGES = 15
MAX_CHANGES = 3
Status = Literal["applied", "unconfirmed", "parked", "skipped", "blocked"]
_LETTER = re.compile(r"cover|letter", re.IGNORECASE)


class FormError(DomainError):
    """The posting cannot be filled (no confirmed candidate)."""


class AskField(DomainModel):
    id: str
    label: str
    kind: FieldKind
    options: tuple[str, ...]


class FormRequest(DomainModel):
    """Leftover eligible fields of one page. Contact, identifiers and legal questions are never included."""

    job_id: str
    title: str
    company: str
    fields: tuple[AskField, ...]
    evidence: str


class FormAnswerPort(Protocol):
    async def answer(self, request: FormRequest) -> dict[str, str]: ...


class ParkStore(Protocol):
    def park(self, job_id: str, record: dict[str, object]) -> None: ...


@dataclass(frozen=True, slots=True)
class ApplyResult:
    status: Status
    reasons: tuple[str, ...] = ()
    details: tuple[str, ...] = ()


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
    ) -> None:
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
        ask = [f for f in snapshot.fields if wanted.get(f.id) is None and askable(f)]
        refused: dict[str, str] = {}
        if ask:
            terms = requirement_terms(job.requirements.requirements) if job.requirements else ()
            request = FormRequest(
                job_id=job.job_id, title=job.posting.title, company=job.posting.company,
                fields=tuple(AskField(id=f.id, label=f.label, kind=f.kind, options=f.options) for f in ask),
                evidence=select_evidence(candidate, terms).model_text(),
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

    async def _submit(self, job: Job, page: PagePort, step: int, pair: DocumentPair) -> ApplyResult:
        for _ in range(MAX_CHANGES + 1):
            if not self.gate.reviewing():
                break
            rows = tuple((f.label, f.value) for f in (await page.snapshot()).fields if f.kind != "file")
            if await self.review(rows) == "submit":
                self.gate.grant(job.job_id)
                break
            route = await self.fill_page(job, page)  # changes: back to filling, then review again
            if route.route != "continue":
                return (
                    ApplyResult("skipped", route.reasons, route.details)
                    if route.route == "skip"
                    else self._park(job, pair, step, route.reasons)
                )
        else:
            return self._park(job, pair, step, ("REVIEW_LIMIT",))
        if not self.gate.dispatch(job.job_id):
            return ApplyResult("blocked", ("NOT_AUTHORIZED",))
        await page.submit()
        if not await page.submitted():
            return ApplyResult("unconfirmed")
        self.gate.confirm(job.job_id)
        return ApplyResult("applied")

    async def apply(
        self, job: Job, pair: DocumentPair, page: PagePort, resume_path: str, letter_path: str | None = None
    ) -> ApplyResult:
        candidate, uploaded, letter_sent = self._candidate(), False, False
        site = urlparse(job.apply_page).hostname or ""
        for step in range(MAX_PAGES):
            snapshot = await page.snapshot()
            if detect_challenge(snapshot):
                if not await self._captcha(page):
                    return self._park(job, pair, step, ("CAPTCHA_TIMEOUT",))
                continue
            if snapshot.auth:
                if self.account is None:
                    return ApplyResult("skipped", ("ACCOUNT_REQUIRED",))
                access = await self.account.access(site, candidate.personal_info.email or "", page)
                if not access.ok:
                    return ApplyResult("skipped", (access.reason,))
                continue
            files = [f for f in snapshot.fields if f.kind == "file"]
            letter = next((f for f in files if _LETTER.search(f.label)), None) if letter_path else None
            upload = next((f for f in files if f is not letter), None)  # the résumé never goes to the letter field
            if upload is not None and not uploaded:
                await page.upload(upload.id, resume_path)
                uploaded = True
            if letter is not None and letter_path and not letter_sent:
                await page.upload(letter.id, letter_path)
                letter_sent = True
            route = await self.fill_page(job, page)
            if route.route != "continue":
                return (
                    ApplyResult("skipped", route.reasons, route.details)
                    if route.route == "skip"
                    else self._park(job, pair, step, route.reasons)
                )
            if (await page.snapshot()).final:
                return await self._submit(job, page, step, pair)
            await page.advance()
        return self._park(job, pair, MAX_PAGES, ("PAGE_LIMIT",))
