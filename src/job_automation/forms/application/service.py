"""Fill, inspect and route one posting. Python decides; the model's tool loop gets only what is left. Never submits."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from functools import partial
from typing import Any, Final, Literal
from urllib.parse import urlparse

from job_automation.candidate.domain.models import ApplicationProfile, Candidate
from job_automation.forms.application.toolbox import FormToolbox
from job_automation.forms.domain.fill import (
    PageRoute,
    expected,
    hard_pii_category,
    is_non_legal_model_target,
    is_user_only,
    open_label,
    route_page,
    saved_answer,
    stored_value,
)
from job_automation.forms.domain.page import FormField, PageSnapshot, detect_challenge
from job_automation.forms.domain.profile_answers import (
    PostingContext,
    ProfileFacts,
    Resolution,
    classify_question,
    is_ambiguous,
    profile_facts,
    resolve_field,
)
from job_automation.forms.ports import (
    UNFILLABLE,
    FormOpenWriterPort,
    FormToolLoopOutcome,
    FormToolLoopPort,
    FormToolLoopRequest,
    PageError,
    PagePort,
    ParkStore,
    ProfileWriteError,
    ProfileWriter,
    PronounPrompt,
)
from job_automation.jobs.domain.models import Job
from job_automation.shared.errors import DomainError
from job_automation.shared.llm import LLMError
from job_automation.tailoring.domain.documents import DocumentPair, without_contact_header

MAX_PAGES = 15
STUCK_LIMIT: Final[int] = 2
SUMMARY_CHARS = 6_000
_LETTER = re.compile(r"\bcover[\s-]+letter\b", re.IGNORECASE)
_RESUME = re.compile(r"\b(?:r[eé]sum[eé]|cv|curriculum vitae)\b", re.IGNORECASE)


def form_trace(record: Callable[[dict[str, Any]], None]) -> Callable[[str, Mapping[str, str]], None]:
    """Adapt structural form events to trace records."""
    def trace(event: str, fields: Mapping[str, str]) -> None:
        record({"event": event, "ts": datetime.now(UTC).isoformat(), "workflow": "form", "detail": {
            "page": int(fields.get("page", "0")), "fields_count": int(fields.get("fields_count", "0")),
            "action": fields.get("action", "none"), "reason": fields.get("reason", ""),
        }})
    return trace


async def _fill(page: PagePort, field: FormField, value: str, left: set[str] | None) -> None:
    """Fill one field. With ``left``, a control that cannot take the value is noted there for the owner. Any other
    page failure names the field's label and kind for the run diary (never the value)."""
    try:
        await page.fill(field.id, value)
    except PageError as exc:
        if left is not None and exc.code in UNFILLABLE:
            left.add(field.id)
            return
        exc.with_field(field)
        raise


def _progress_sig(snap: PageSnapshot) -> tuple[str, frozenset[str], str]:
    return (
        snap.url,
        frozenset(f"{f.id}:{f.kind}:{f.label}" for f in snap.fields),
        snap.step_signature or f"{snap.auth}:{snap.final}:{snap.has_next_button}",
    )


def posting_country(job: Job) -> str | None:
    """The one country the posting is for, or None when it names none or several."""
    facts = job.posting
    if facts.location and facts.location.country_code:
        return facts.location.country_code
    return facts.remote_country_codes[0] if len(facts.remote_country_codes) == 1 else None


class FormError(DomainError):
    """The posting cannot be filled (no confirmed candidate)."""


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
    status: Literal["captcha", "review", "parked", "skipped", "blocked"]
    cursor: FormCursor
    reasons: tuple[str, ...] = ()
    calls: int = 0  # pages filled in this step
    details: tuple[str, ...] = ()
    manual: tuple[str, ...] = ()  # fields the owner completes in the open browser before submitting


POSTING_LLM_BUDGET = 10  # G4: model calls (tool loop + open writer) one posting may spend


LATER_PAGES = "Later pages were not checked and may hold legal questions: check every one before you click Submit"


def _checklist(manual: tuple[str, ...], final: bool) -> tuple[str, ...]:
    """What the owner completes; when the app stops before the last page, say that the rest is unseen."""
    return manual if final or not manual else (*manual, LATER_PAGES)


@dataclass
class _Prefill:
    """One page after the deterministic pass: what Python wants in each field and what it left open."""

    snapshot: PageSnapshot
    wanted: dict[str, str | None]
    owned: dict[str, Resolution] = field(default_factory=dict)
    refused: dict[str, str] = field(default_factory=dict)
    reasons: set[str] = field(default_factory=set)
    pronoun_asked: int = 0


@dataclass
class _Filling:
    """One `fill` in progress: the posting on the open page, its cursor and what it has spent."""

    page: PagePort
    job: Job
    pair: DocumentPair
    candidate: Candidate
    posting: PostingContext
    cursor: FormCursor
    resume_text: str
    resume_path: str
    letter_path: str | None
    llm_calls_left: int = POSTING_LLM_BUDGET  # every page and the writer draw from it
    calls: int = 0

    @property
    def site(self) -> str:
        return urlparse(self.job.apply_page).hostname or ""

    def captcha(self) -> FillStep:
        return FillStep("captcha", replace(self.cursor, phase="captcha"), (), self.calls)

    def skipped(self, reason: str) -> FillStep:
        return FillStep("skipped", self.cursor, (reason,), self.calls)

    def mark_filled(self) -> None:
        self.cursor = replace(self.cursor, filled_pages=(*self.cursor.filled_pages, self.cursor.page_index))

    async def challenged(self) -> bool:
        return detect_challenge(await self.page.snapshot())


@dataclass
class _StuckGuard:
    """Counts how often in a row the page came back unchanged."""

    previous: tuple[str, frozenset[str], str] | None = None
    repeats: int = 0

    def stuck(self, snapshot: PageSnapshot) -> bool:
        signature = _progress_sig(snapshot)
        self.repeats = self.repeats + 1 if signature == self.previous else 0
        self.previous = signature
        return self.repeats >= STUCK_LIMIT


@dataclass(eq=False, repr=False, kw_only=True)  # no repr: the callables close over personal data
class FormService:
    candidate: Callable[[], Candidate | None]
    repository: ParkStore
    tool_loop: FormToolLoopPort
    answers: Callable[[str, str], str | None] | None = None
    trace: Callable[[str, Mapping[str, str]], None] | None = None
    pronoun_prompt: PronounPrompt | None = None
    profile_writer: ProfileWriter | None = None
    open_writer: FormOpenWriterPort | None = None
    hand_over: bool = False  # an owner waits at the browser: a box that cannot be filled is left to them
    _left: set[str] | None = field(default=None, init=False)  # this page's unfillable fields; None: a failure raises
    _pronoun_asked: set[str] = field(default_factory=set, init=False)  # job ids asked, at most once per form

    def _candidate(self) -> Candidate:
        found = self.candidate()
        if found is None:
            raise FormError("forms:no_candidate")
        return found

    def _known(
        self, candidate: Candidate, job: Job, field: FormField, fields: Sequence[FormField],
        posting: PostingContext | None = None,
    ) -> str | None:
        """Confirmed facts first, then a saved human answer that still fits the field."""
        posting = posting or self._posting_context(job)
        value = expected(candidate, field)
        if value is None:
            value = (
                self._legal_radio(candidate, field, fields, posting)
                if field.group else self._legal_fact(candidate, field, posting)
            )  # fmt: skip
        if value is None and self.answers is not None:
            found = saved_answer(
                self.answers, job.posting.company, open_label(field, fields), posting.country, job.job_id
            )
            value = stored_value(field, found)
        return value

    def _legal_fact(self, candidate: Candidate, field: FormField, posting: PostingContext) -> str | None:
        """What the confirmed facts for the asked country say: this outranks anything saved earlier."""
        if classify_question(field.label) not in ("sponsorship", "work_authorization"):
            return None
        found = resolve_field(field, self._facts(candidate), posting)
        return None if found is None else found.value

    def _legal_radio(
        self, candidate: Candidate, field: FormField, fields: Sequence[FormField], posting: PostingContext
    ) -> str | None:
        """Work authorization or sponsorship asked as radio buttons: tick the one the confirmed facts support."""
        question, _, option = field.label.rpartition(" — ")
        if not question or is_user_only(question):
            return None
        if classify_question(question) not in ("sponsorship", "work_authorization"):
            return None
        options = [f.label.rpartition(" — ")[2] for f in fields if f.group == field.group]
        asked = FormField(id=field.id, label=question, kind="select", options=tuple(options))
        found = resolve_field(asked, self._facts(candidate), posting)
        return "true" if found is not None and found.value == option else None

    @staticmethod
    def _posting_context(job: Job) -> PostingContext:
        facts = job.posting
        country = posting_country(job)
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

    async def _prefill_page(self, job: Job, candidate: Candidate, page: PagePort, posting: PostingContext) -> _Prefill:
        """Fill deterministic profile/resolved answers on the current page with zero model calls."""
        self._left = set() if self.hand_over else None
        snapshot = await page.snapshot()
        wanted = {
            f.id: self._known(candidate, job, f, snapshot.fields, posting)
            for f in snapshot.fields if f.kind != "file"
        }  # fmt: skip
        for item in snapshot.fields:
            value = wanted.get(item.id)
            if value is not None and item.value != value:
                await _fill(page, item, value, self._left)
        for item in snapshot.fields:
            if hard_pii_category(item.label) is not None and self.trace is not None:
                self.trace("form_field_bypass", {"field_id": item.id, "category": "hard_pii"})
        pre = _Prefill(snapshot, wanted)
        await self._resolve_owned(job, candidate, page, posting, pre)
        return pre

    async def _resolve_owned(
        self, job: Job, candidate: Candidate, page: PagePort, posting: PostingContext, pre: _Prefill
    ) -> None:
        """Answer the profile-derived questions the confirmed facts and saved answers left open."""
        facts = self._facts(candidate)
        for item in pre.snapshot.fields:
            if item.kind not in ("text", "textarea", "select") or hard_pii_category(item.label) is not None:
                continue
            if pre.wanted.get(item.id) is not None:
                continue
            res = resolve_field(item, facts, posting)
            if res is None and self._may_ask_pronouns(job, item, facts):
                given = self._ask_pronouns(job, item, pre)
                if given is not None:
                    facts = replace(facts, pronouns=given)
                    res = resolve_field(item, facts, posting)
            if res is None:
                continue
            pre.owned[item.id] = res
            pre.wanted[item.id] = res.value
            if res.value is not None:
                if item.value != res.value:
                    await _fill(page, item, res.value, self._left)
            elif res.reason is not None and is_ambiguous(item, res):
                pre.refused[item.id] = res.reason
        pre.reasons |= {r.reason for r in pre.owned.values() if r.reason}

    def _may_ask_pronouns(self, job: Job, item: FormField, facts: ProfileFacts) -> bool:
        return (
            facts.pronouns is None
            and classify_question(item.label) == "pronouns"
            and self.pronoun_prompt is not None
            and job.job_id not in self._pronoun_asked
        )

    def _ask_pronouns(self, job: Job, item: FormField, pre: _Prefill) -> str | None:
        """Ask the owner once per form and save what they give; None when they give nothing."""
        assert self.pronoun_prompt is not None
        self._pronoun_asked.add(job.job_id)
        pre.pronoun_asked += 1
        given = self.pronoun_prompt.ask_pronouns(item.options)
        if given is not None and self.profile_writer is not None:
            try:
                self.profile_writer.save_pronouns(given)
            except ProfileWriteError:
                pre.reasons.add("pronoun_persist_failed")
        return given

    async def _refill_newly_mounted(
        self, job: Job, candidate: Candidate, page: PagePort, wanted: dict[str, str | None]
    ) -> PageSnapshot:
        after = await page.snapshot()
        refilled = False
        for item in after.fields:
            if item.kind != "file" and item.id not in wanted:
                known = self._known(candidate, job, item, after.fields)
                wanted[item.id] = known
                if known is not None and item.value != known:
                    await _fill(page, item, known, self._left)
                    refilled = True
        return await page.snapshot() if refilled else after

    def _page_trace(
        self, fields: Sequence[FormField], pre: _Prefill | None = None, *, asked: int = 0, calls: int = 0,
        accepted: int = 0, extra: Mapping[str, str] | None = None, page_index: int = 0, action: str = "fill",
        reason: str = "",
    ) -> None:  # fmt: skip
        """One `form_page_answers` event: counts and reason codes only, never a label, option or value."""
        sent = [f for f in fields if f.kind != "file" and hard_pii_category(f.label) is None]
        if self.trace is None or (not sent and not extra):
            return
        pre = pre or _Prefill(PageSnapshot(), {})
        payload = {
            "page": str(page_index), "fields_count": str(len(fields)), "action": action, "reason": reason,
            "fields": str(len(sent)), "resolved": str(sum(1 for f in sent if pre.wanted.get(f.id) is not None)),
            "owned": str(len(pre.owned)), "asked": str(asked), "calls": str(calls), "accepted": str(accepted),
            "pronoun_asked": str(pre.pronoun_asked), "reasons": ",".join(sorted(pre.reasons)),
        }
        if extra:
            payload.update(extra)
        self.trace("form_page_answers", payload)

    def _park_step(self, run: _Filling, reasons: tuple[str, ...], details: tuple[str, ...] = ()) -> FillStep:
        """Keep what the resolve step needs: documents, the open questions and the step to resume at."""
        job, pair = run.job, run.pair
        self.repository.park(
            job.job_id,
            {"reasons": list(reasons), "step": run.cursor.page_index,
             "documents": {"resume": pair.resume.revision, "letter": pair.letter.revision},
             "questions": [r.partition(":")[2] for r in reasons if r.startswith("MISSING:")]},
        )  # fmt: skip
        return FillStep("parked", run.cursor, reasons, run.calls, details)

    def _final(self, run: _Filling, manual: tuple[str, ...] = ()) -> FillStep:
        """The last page is filled: it goes to the owner, who alone can submit it."""
        return FillStep("review", replace(run.cursor, phase="review"), (), run.calls, manual=manual)

    @staticmethod
    def _tool_trace_extra(status: str, refusals: int = 0, drafted: int = 0) -> dict[str, str]:
        return {"form_tool_outcome": status, "protected_refusals": str(refusals), "open_drafted": str(drafted)}

    async def _run_tool_loop(self, run: _Filling) -> tuple[FormToolLoopOutcome, FormToolbox]:
        job = run.job
        toolbox = FormToolbox(
            page=run.page,
            candidate=run.candidate,
            open_writer=self.open_writer,
            posting_title=job.posting.title,
            company=job.posting.company,
            resume_context=run.resume_text,
            answers=self.answers,
            posting=run.posting,
            job_id=job.job_id,
            hand_over=self.hand_over,
        )
        reserve = 1 if self.open_writer is not None else 0  # the page's single writer call is outside the loop count
        base = FormToolLoopRequest(site=run.site, posting_title=job.posting.title, company=job.posting.company)
        req = base.model_copy(update={"max_llm_calls": min(base.max_llm_calls, run.llm_calls_left - reserve)})
        outcome = await self.tool_loop.run(req, toolbox)
        run.llm_calls_left = max(0, run.llm_calls_left - outcome.llm_calls_used - toolbox.writer_calls)
        return outcome, toolbox

    async def _fill_form_with_tools(self, run: _Filling) -> FillStep | tuple[PageRoute, bool]:
        """Deterministic answers, then the tool loop for what is left. A step stops the fill; else the page's
        route and whether the loop already opened the next page."""
        pre = await self._prefill_page(run.job, run.candidate, run.page, run.posting)
        prefilled = await self._refill_newly_mounted(run.job, run.candidate, run.page, pre.wanted)
        if detect_challenge(prefilled):
            return run.captcha()
        # Only a required field the profile left empty calls for the model; empty optional fields stay empty.
        targets = [f for f in prefilled.fields if f.required and is_non_legal_model_target(f, run.candidate)]
        index = run.cursor.page_index
        if not targets:
            extra = self._tool_trace_extra("deterministic")
            self._page_trace(prefilled.fields, pre, extra=extra, page_index=index)
            return route_page(prefilled, pre.wanted, pre.refused, self._left or ()), False

        try:
            outcome, toolbox = await self._run_tool_loop(run)
        except LLMError:
            return self._park_step(run, ("LLM_ERROR",))

        extra = self._tool_trace_extra(
            outcome.status, max(outcome.protected_refusals, toolbox.protected_refusals),
            max(outcome.open_drafted, toolbox.open_drafted),
        )
        trace = partial(
            self._page_trace, pre=pre, asked=len(targets), calls=outcome.llm_calls_used,
            accepted=len(toolbox.filled_non_legal_ids), extra=extra, page_index=index,
        )  # fmt: skip
        stopped = self._loop_stop(run, outcome, toolbox, extra)
        if stopped is not None or toolbox.pages_advanced > 0:
            trace(prefilled.fields)
            return stopped or (PageRoute("continue"), True)

        if self._left is not None:
            self._left |= toolbox.unfillable
        after = await self._refill_newly_mounted(run.job, run.candidate, run.page, pre.wanted)
        if detect_challenge(after):
            return run.captcha()
        filled_set = set(toolbox.filled_non_legal_ids)
        for item in after.fields:
            if item.id in filled_set and item.id not in pre.wanted and item.value.strip():
                pre.wanted[item.id] = item.value
        trace(after.fields)
        return route_page(after, pre.wanted, pre.refused, self._left or ()), False

    def _loop_stop(
        self, run: _Filling, outcome: FormToolLoopOutcome, toolbox: FormToolbox, extra: dict[str, str]
    ) -> FillStep | None:
        """A model's park is a request, not a verdict: after `unresolvable_field` the page read back decides
        (it names any empty field)."""
        if outcome.status == "unresolvable_field":
            extra["model_park_rechecked"] = "1"  # codes only in the trace: the model's text stays out
            return None
        if outcome.status == "captcha":
            return run.captcha()
        if outcome.status == "budget_exhausted":
            return self._park_step(run, ("TOOL_BUDGET_EXHAUSTED",))
        if toolbox.parked_reason is not None:
            return self._park_step(run, (toolbox.parked_reason,))
        return None

    async def fill(
        self,
        page: PagePort,
        job: Job,
        pair: DocumentPair,
        cursor: FormCursor | None,
        *,
        resume_path: str,
        letter_path: str | None = None,
        resume_context: str | None = None,
    ) -> FillStep:
        """Fill from the cursor until the first CAPTCHA, the final page, or a park/skip; never clicks submit."""
        candidate = self._candidate()
        self.repository.begin_posting(job.job_id)
        res_text = without_contact_header(resume_context if resume_context is not None else pair.resume.text)
        if pair.resume.basis != candidate.review_stamp:  # written before the last résumé check: never sent
            res_text = ""
        run = _Filling(
            page, job, pair, candidate, self._posting_context(job),
            cursor or FormCursor(job.job_id, 0, (), "open", None), res_text, resume_path, letter_path,
        )  # fmt: skip
        guard = _StuckGuard()
        for index in range(run.cursor.page_index, MAX_PAGES):  # A CAPTCHA does not advance the application page.
            run.cursor = replace(run.cursor, page_index=index, phase="filling")
            step = await self._visit_page(run, guard)
            if step is not None:
                return step
        run.cursor = replace(run.cursor, page_index=MAX_PAGES)
        return self._park_step(run, ("PAGE_LIMIT",))

    async def _visit_page(self, run: _Filling, guard: _StuckGuard) -> FillStep | None:
        """Work on the page now shown; None means read the page again."""
        snapshot = await run.page.snapshot()
        if detect_challenge(snapshot):
            return run.captcha()
        if guard.stuck(snapshot):
            return self._park_stuck(run, snapshot)
        if snapshot.auth:  # the app holds no site accounts: a sign-in page is set aside untouched
            extra = self._tool_trace_extra("sign_in")
            self._page_trace(snapshot.fields, extra=extra, page_index=run.cursor.page_index)
            return run.skipped("ACCOUNT_REQUIRED")
        if await self._upload_documents(run, snapshot):
            return run.captcha()
        return await self._tool_page(run)

    def _park_stuck(self, run: _Filling, snapshot: PageSnapshot) -> FillStep:
        index = run.cursor.page_index
        reason = "cookie_blocked" if snapshot.cookie_banner_survived else "stuck_no_progress"
        detail = f"page={index} fields={len(snapshot.fields)} action=none reason={reason}"
        self._page_trace(snapshot.fields, extra={"guard": "stuck"}, page_index=index, action="none", reason=reason)
        return self._park_step(run, (reason,), (detail,))

    async def _upload_documents(self, run: _Filling, snapshot: PageSnapshot) -> bool:
        """Attach each document once to its one matching box; True when a CAPTCHA appeared."""
        files = [f for f in snapshot.fields if f.kind == "file"]
        letters = [f for f in files if _LETTER.search(f.label)]
        resumes = [f for f in files if f not in letters and _RESUME.search(f.label)]
        if len(resumes) == 1 and not run.cursor.uploaded:
            await run.page.upload(resumes[0].id, run.resume_path)
            run.cursor = replace(run.cursor, uploaded=True)
            if await run.challenged():
                return True
        if len(letters) == 1 and run.letter_path and not run.cursor.letter_sent:
            await run.page.upload(letters[0].id, run.letter_path)
            run.cursor = replace(run.cursor, letter_sent=True)
            return await run.challenged()
        return False

    async def _tool_page(self, run: _Filling) -> FillStep | None:
        """Fill one page with the tool loop and move on."""
        run.calls += 1
        result = await self._fill_form_with_tools(run)
        if isinstance(result, FillStep):
            return result
        route, already_advanced = result
        if route.route != "continue":
            return self._park_step(run, route.reasons)
        if run.cursor.page_index not in run.cursor.filled_pages:
            run.mark_filled()
        if route.manual:
            return self._final(run, _checklist(route.manual, (await run.page.snapshot()).final))
        if already_advanced:
            return None
        after = await run.page.snapshot()
        if detect_challenge(after):
            return run.captcha()
        if after.final:
            return self._final(run)
        await run.page.advance()
        return None
