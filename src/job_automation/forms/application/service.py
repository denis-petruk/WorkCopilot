"""Fill, inspect, route and submit one posting. Python decides; one model call per page at most, for leftovers."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, Final, Literal
from urllib.parse import urlparse

from job_automation.candidate.domain.models import ApplicationProfile, Candidate
from job_automation.candidate.domain.privacy import redact_hard_pii
from job_automation.forms.application.account import AccountService
from job_automation.forms.application.submit import SubmissionGate
from job_automation.forms.application.toolbox import FormToolbox, SecretVault, effective_auth_step
from job_automation.forms.domain.fill import (
    MAX_ANSWER_CHARS,
    PageRoute,
    askable,
    expected,
    hard_pii_category,
    invented_contact,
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
    profile_facts,
    resolve_field,
)
from job_automation.forms.domain.validate import validate_answers
from job_automation.forms.ports import (
    UNFILLABLE,
    AskField,
    FormAnswerPort,
    FormOpenWriterPort,
    FormRequest,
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
from job_automation.tailoring.domain.documents import (
    DocumentPair,
    requirement_terms,
    select_evidence,
    without_contact_header,
)

MAX_PAGES = 15
STUCK_LIMIT: Final[int] = 2
MAX_CHANGES = 3
MAX_EMPTY_CALLS = 3  # empty model results per posting before the rest goes to MISSING (D14)
SUMMARY_CHARS = 6_000
Status = Literal["applied", "unconfirmed", "parked", "skipped", "blocked"]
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
        snap.step_signature or f"{snap.auth_step}:{snap.final}:{snap.has_next_button}",
    )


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
    manual: tuple[str, ...] = ()  # fields the owner completes in the open browser before submitting


@dataclass(frozen=True, slots=True)
class SubmitStep:
    status: Literal["applied", "unconfirmed", "blocked"]
    reasons: tuple[str, ...] = ()


POSTING_LLM_BUDGET = 10  # G4: model calls (tool loop + open writer) one posting may spend


LATER_PAGES = "Later pages were not checked and may hold legal questions: check every one before you click Submit"


def _checklist(manual: tuple[str, ...], final: bool) -> tuple[str, ...]:
    """What the owner completes; when the app stops before the last page, say that the rest is unseen."""
    return manual if final or not manual else (*manual, LATER_PAGES)


class _CallBudget:
    """Remaining model calls for one posting; the auth step, every page and the writer draw from it."""

    def __init__(self, total: int = POSTING_LLM_BUDGET) -> None:
        self.remaining = total

    def spend(self, calls: int) -> None:
        self.remaining = max(0, self.remaining - calls)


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
        tool_loop: FormToolLoopPort | None = None,
        open_writer: FormOpenWriterPort | None = None,
        hand_over: bool = False,
    ) -> None:
        self.hand_over = hand_over  # an owner waits at the browser: a box that cannot be filled is left to them
        self._left: set[str] | None = None  # this page's fields that could not be filled; None: a failure raises
        self.term_expander, self.trace = term_expander, trace
        self.pronoun_prompt, self.profile_writer = pronoun_prompt, profile_writer
        self.tool_loop, self.open_writer = tool_loop, open_writer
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

    def posting_country(self, job: Job) -> str | None:
        return self._posting_context(job).country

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

    async def _prefill_page(
        self, job: Job, candidate: Candidate, page: PagePort, posting: PostingContext
    ) -> tuple[PageSnapshot, dict[str, str | None], dict[str, Resolution], dict[str, str], set[str], int]:
        """Fill deterministic profile/resolved answers on the current page with zero model calls."""
        self._left = set() if self.hand_over else None
        snapshot = await page.snapshot()
        wanted = {
            f.id: self._known(candidate, job, f, snapshot.fields, posting)
            for f in snapshot.fields if f.kind != "file"
        }  # fmt: skip
        for field in snapshot.fields:
            if wanted.get(field.id) is not None and field.value != wanted[field.id]:
                await _fill(page, field, str(wanted[field.id]), self._left)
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
                    await _fill(page, field, res.value, self._left)
            elif field.options and res.reason is not None and res.reason.endswith("_option_ambiguous"):
                refused[field.id] = res.reason
        reasons = {r.reason for r in owned.values() if r.reason} | pre_reasons
        return snapshot, wanted, owned, refused, reasons, pronoun_asked

    async def _refill_newly_mounted(
        self, job: Job, candidate: Candidate, page: PagePort, wanted: dict[str, str | None]
    ) -> PageSnapshot:
        after = await page.snapshot()
        refilled = False
        for field in after.fields:
            if field.kind != "file" and field.id not in wanted:
                known = self._known(candidate, job, field, after.fields)
                wanted[field.id] = known
                if known is not None and field.value != known:
                    await _fill(page, field, known, self._left)
                    refilled = True
        return await page.snapshot() if refilled else after

    async def fill_page(
        self, job: Job, page: PagePort, posting: PostingContext | None = None, *, resume_text: str | None = None,
        page_index: int = 0,
    ) -> PageRoute:
        """Known values, resolver answers, then one model call for what remains; route from what the page holds."""
        candidate = self._candidate()
        posting = posting or self._posting_context(job)
        snapshot, wanted, owned, refused, reasons, pronoun_asked = await self._prefill_page(
            job, candidate, page, posting
        )
        ask = [f for f in snapshot.fields if wanted.get(f.id) is None and f.id not in owned and askable(f)]
        asked_ids = {f.id for f in ask}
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
                if value is not None and len(value) <= MAX_ANSWER_CHARS and not invented_contact(value, candidate):
                    await _fill(page, field, value, self._left)
                    wanted[field.id] = value
                    accepted += 1
                elif field.id in plain or field.id in refused:
                    dropped += 1
            if called and accepted == 0:
                self._empty[job.job_id] = self._empty.get(job.job_id, 0) + 1
        self._page_trace(
            snapshot.fields, owned, wanted, len(ask), calls, accepted, dropped, corrected, reasons, pronoun_asked,
            page_index=page_index,
        )
        final_snap = await self._refill_newly_mounted(job, candidate, page, wanted)
        return route_page(final_snap, wanted, refused, self._left or ())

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
        pronoun_asked: int = 0, extra: Mapping[str, str] | None = None,
        page_index: int = 0, action: str = "fill", reason: str = "",
    ) -> None:  # fmt: skip
        """One `form_page_answers` event: counts and reason codes only, never a label, option or value."""
        sent = [f for f in fields if f.kind != "file" and hard_pii_category(f.label) is None]
        if self.trace is None or (not sent and not extra):
            return
        payload = {
            "page": str(page_index), "fields_count": str(len(fields)), "action": action, "reason": reason,
            "fields": str(len(sent)), "resolved": str(sum(1 for f in sent if wanted.get(f.id) is not None)),
            "owned": str(len(owned)), "asked": str(asked), "calls": str(calls), "accepted": str(accepted),
            "dropped": str(dropped), "option_corrected": str(corrected),
            "pronoun_asked": str(pronoun_asked), "reasons": ",".join(sorted(reasons)),
        }
        if extra:
            payload.update(extra)
        self.trace("form_page_answers", payload)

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
        """A page that needs answers only the owner has: keep what Stage 05 needs."""
        self._park(job, pair, cursor.page_index, route.reasons)
        return FillStep("parked", cursor, route.reasons, calls)

    def _final(self, cursor: FormCursor, calls: int, manual: tuple[str, ...] = ()) -> FillStep:
        """The last page is filled: user review when the gate asks for it, else the automatic click. A form with
        fields left for the owner is always theirs to review."""
        if manual or self.gate.reviewing():
            return FillStep("review", replace(cursor, phase="review"), (), calls, manual=manual)
        return FillStep("auto_submit", replace(cursor, phase="submitting"), (), calls)

    @staticmethod
    def _tool_trace_extra(
        auth_step: str,
        outcome_status: str,
        *,
        protected_refusals: int = 0,
        hidden_password_skipped: int = 0,
        open_drafted: int = 0,
    ) -> dict[str, str]:
        return {
            "auth_step": auth_step,
            "form_tool_outcome": outcome_status,
            "protected_refusals": str(protected_refusals),
            "hidden_password_skipped": str(hidden_password_skipped),
            "open_drafted": str(open_drafted),
        }

    async def _run_tool_loop(
        self,
        *,
        page: PagePort,
        job: Job,
        candidate: Candidate,
        site: str,
        resume_context: str,
        posting: PostingContext,
        budget: _CallBudget,
    ) -> tuple[FormToolLoopOutcome, FormToolbox]:
        assert self.tool_loop is not None
        vault = SecretVault()
        toolbox = FormToolbox(
            site=site,
            page=page,
            candidate=candidate,
            accounts=self.account.accounts if self.account is not None else None,
            keys=self.account.keys if self.account is not None else None,
            mail=self.account.mail if self.account is not None else None,
            open_writer=self.open_writer,
            vault=vault,
            posting_title=job.posting.title,
            company=job.posting.company,
            resume_context=resume_context,
            pause=self.account.pause if self.account is not None else self.pause,
            answers=self.answers,
            posting=posting,
            job_id=job.job_id,
            hand_over=self.hand_over,
        )
        reserve = 1 if self.open_writer is not None else 0  # the page's single writer call is outside the loop count
        base = FormToolLoopRequest(site=site, posting_title=job.posting.title, company=job.posting.company)
        req = base.model_copy(update={"max_llm_calls": min(base.max_llm_calls, budget.remaining - reserve)})
        try:
            outcome = await self.tool_loop.run(req, toolbox)
        finally:
            vault.clear()
        budget.spend(outcome.llm_calls_used + toolbox.writer_calls)
        return outcome, toolbox

    def _outcome_stop(
        self,
        job: Job,
        pair: DocumentPair,
        cur: FormCursor,
        outcome: FormToolLoopOutcome,
        calls: int,
    ) -> FillStep | None:
        if outcome.status == "captcha":
            return FillStep("captcha", replace(cur, phase="captcha"), (), calls)
        if outcome.status == "secondary_mfa":
            return FillStep("skipped", cur, ("MFA",), calls)
        if outcome.status == "sso_only":
            return FillStep("skipped", cur, ("SSO_ONLY",), calls)
        if outcome.status == "auth_failed":
            return FillStep("skipped", cur, (outcome.reason_code or "AUTH_FAILED",), calls)
        if outcome.status == "budget_exhausted":
            reason = "TOOL_BUDGET_EXHAUSTED"
            self._park(job, pair, cur.page_index, (reason,))
            return FillStep("parked", cur, (reason,), calls)
        if outcome.status == "unresolvable_field":
            reason = outcome.reason_code or "UNRESOLVABLE_FIELD"
            self._park(job, pair, cur.page_index, (reason,))
            return FillStep("parked", cur, (reason,), calls)
        return None

    async def _fill_form_with_tools(
        self,
        *,
        page: PagePort,
        job: Job,
        pair: DocumentPair,
        candidate: Candidate,
        site: str,
        resume_context: str,
        posting: PostingContext,
        cur: FormCursor,
        calls: int,
        budget: _CallBudget,
    ) -> tuple[PageRoute | None, FillStep | None, bool]:
        _, wanted, owned, refused, reasons, pronoun_asked = await self._prefill_page(
            job, candidate, page, posting
        )
        prefilled = await self._refill_newly_mounted(job, candidate, page, wanted)
        if detect_challenge(prefilled):
            return None, FillStep("captcha", replace(cur, phase="captcha"), (), calls), False
        # Only a required field the profile left empty calls for the model; empty optional fields stay empty.
        targets = [f for f in prefilled.fields if f.required and is_non_legal_model_target(f, candidate)]
        if not targets:
            self._page_trace(
                prefilled.fields, owned, wanted, 0, 0, 0, 0, 0, reasons, pronoun_asked,
                extra=self._tool_trace_extra("none", "deterministic"), page_index=cur.page_index,
            )  # fmt: skip
            return route_page(prefilled, wanted, refused, self._left or ()), None, False

        try:
            outcome, toolbox = await self._run_tool_loop(
                page=page, job=job, candidate=candidate, site=site, resume_context=resume_context,
                posting=posting, budget=budget,
            )  # fmt: skip
        except LLMError:
            self._park(job, pair, cur.page_index, ("LLM_ERROR",))
            return None, FillStep("parked", cur, ("LLM_ERROR",), calls), False

        extra = self._tool_trace_extra(
            toolbox.last_auth_step,
            outcome.status,
            protected_refusals=max(outcome.protected_refusals, toolbox.protected_refusals),
            hidden_password_skipped=toolbox.hidden_password_skipped,
            open_drafted=max(outcome.open_drafted, toolbox.open_drafted),
        )
        # A model's park is a request, not a verdict: the page read back below decides (it names any empty field).
        model_park = (outcome.reason_code or toolbox.parked_reason or "UNRESOLVABLE_FIELD") \
            if outcome.status == "unresolvable_field" else ""
        if model_park:
            extra["model_park_rechecked"] = "1"  # codes only in the trace: the model's text stays out
        stopped = None if model_park else self._outcome_stop(job, pair, cur, outcome, calls)
        if stopped is not None:
            self._page_trace(
                prefilled.fields, owned, wanted, len(targets), outcome.llm_calls_used,
                len(toolbox.filled_non_legal_ids), 0, 0, reasons, pronoun_asked, extra=extra, page_index=cur.page_index,
            )  # fmt: skip
            return None, stopped, False
        if toolbox.parked_reason is not None and not model_park:
            self._page_trace(
                prefilled.fields, owned, wanted, len(targets), outcome.llm_calls_used,
                len(toolbox.filled_non_legal_ids), 0, 0, reasons, pronoun_asked, extra=extra, page_index=cur.page_index,
            )  # fmt: skip
            self._park(job, pair, cur.page_index, (toolbox.parked_reason,))
            return None, FillStep("parked", cur, (toolbox.parked_reason,), calls), False
        if toolbox.pages_advanced > 0:
            self._page_trace(
                prefilled.fields, owned, wanted, len(targets), outcome.llm_calls_used,
                len(toolbox.filled_non_legal_ids), 0, 0, reasons, pronoun_asked, extra=extra, page_index=cur.page_index,
            )  # fmt: skip
            return PageRoute("continue"), None, True

        if self._left is not None:
            self._left |= toolbox.unfillable
        after = await self._refill_newly_mounted(job, candidate, page, wanted)
        if detect_challenge(after):
            return None, FillStep("captcha", replace(cur, phase="captcha"), (), calls), False
        filled_set = set(toolbox.filled_non_legal_ids)
        for field in after.fields:
            if field.id in filled_set and field.id not in wanted and field.value.strip():
                wanted[field.id] = field.value
        self._page_trace(
            after.fields, owned, wanted, len(targets), outcome.llm_calls_used,
            len(toolbox.filled_non_legal_ids), 0, 0, reasons, pronoun_asked, extra=extra, page_index=cur.page_index,
        )  # fmt: skip
        return route_page(after, wanted, refused, self._left or ()), None, False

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
        resume_context: str | None = None,
    ) -> FillStep:
        """Fill from the cursor until the first CAPTCHA, the final page, or a park/skip; never clicks submit."""
        candidate, calls, budget = self._candidate(), 0, _CallBudget()
        self.repository.begin_posting(job.job_id)
        cur = cursor or FormCursor(job.job_id, 0, (), "open", None)
        res_text = without_contact_header(resume_context if resume_context is not None else pair.resume.text)
        if pair.resume.basis != candidate.review_stamp:  # written before the last résumé check: never sent
            res_text = ""
        site = urlparse(job.apply_page).hostname or ""
        posting = self._posting_context(job)
        if recheck:  # changes requested at the final review: the current page only, once
            if detect_challenge(await page.snapshot()):
                return FillStep("captcha", replace(cur, phase="captcha"), (), calls)
            if self.tool_loop is None:
                direct_route = await self.fill_page(job, page, resume_text=res_text)
                if detect_challenge(await page.snapshot()):
                    return FillStep("captcha", replace(cur, phase="captcha"), (), 1)
                return self._routed(job, pair, cur, direct_route, 1)
            route, stopped, _ = await self._fill_form_with_tools(
                page=page, job=job, pair=pair, candidate=candidate, site=site,
                resume_context=res_text, posting=posting, cur=cur, calls=1, budget=budget,
            )  # fmt: skip
            return stopped if stopped is not None else self._routed(job, pair, cur, route or PageRoute("continue"), 1)
        filled = list(cur.filled_pages)
        start = cur.page_index  # A CAPTCHA does not advance the application page.
        previous_sig: tuple[str, frozenset[str], str] | None = None
        stuck = 0
        for step in range(start, MAX_PAGES):
            cur = replace(cur, page_index=step, filled_pages=tuple(filled), phase="filling")
            snapshot = await page.snapshot()
            if detect_challenge(snapshot):
                return FillStep("captcha", replace(cur, phase="captcha"), (), calls)
            signature = _progress_sig(snapshot)
            stuck = stuck + 1 if signature == previous_sig else 0
            previous_sig = signature
            if stuck >= STUCK_LIMIT:
                reason = "cookie_blocked" if snapshot.cookie_banner_survived else "stuck_no_progress"
                detail = f"page={step} fields={len(snapshot.fields)} action=none reason={reason}"
                self._page_trace(snapshot.fields, {}, {}, 0, 0, 0, 0, 0, set(), extra={"guard": "stuck"},
                                 page_index=step, action="none", reason=reason)
                self._park(job, pair, step, (reason,))
                return FillStep("parked", cur, (reason,), calls, (detail,))
            auth_step = effective_auth_step(snapshot)
            if snapshot.auth or auth_step != "none":
                if auth_step == "secondary_mfa":
                    self._page_trace(
                        snapshot.fields, {}, {}, 0, 0, 0, 0, 0, set(),
                        extra=self._tool_trace_extra("secondary_mfa", "secondary_mfa"), page_index=step,
                    )
                    return FillStep("skipped", cur, ("MFA",), calls)
                if auth_step == "sso_only":
                    self._page_trace(
                        snapshot.fields, {}, {}, 0, 0, 0, 0, 0, set(),
                        extra=self._tool_trace_extra("sso_only", "sso_only"), page_index=step,
                    )
                    return FillStep("skipped", cur, ("SSO_ONLY",), calls)
                if self.account is None:
                    return FillStep("skipped", cur, ("ACCOUNT_REQUIRED",), calls)
                if self.tool_loop is not None and snapshot.auth_controls:
                    try:
                        outcome, toolbox = await self._run_tool_loop(
                            page=page, job=job, candidate=candidate, site=site, resume_context=res_text,
                            posting=posting, budget=budget,
                        )  # fmt: skip
                    except LLMError:
                        self._park(job, pair, cur.page_index, ("LLM_ERROR",))
                        return FillStep("parked", cur, ("LLM_ERROR",), calls)
                    extra = self._tool_trace_extra(
                        toolbox.last_auth_step if toolbox.last_auth_step != "none" else auth_step,
                        outcome.status,
                        protected_refusals=max(outcome.protected_refusals, toolbox.protected_refusals),
                        hidden_password_skipped=toolbox.hidden_password_skipped,
                        open_drafted=max(outcome.open_drafted, toolbox.open_drafted),
                    )
                    self._page_trace(
                        snapshot.fields, {}, {}, 0, outcome.llm_calls_used, 0, 0, 0, set(), extra=extra, page_index=step
                    )
                    stopped = self._outcome_stop(job, pair, cur, outcome, calls)
                    if stopped is not None:
                        return stopped
                    if toolbox.parked_reason is not None:
                        self._park(job, pair, cur.page_index, (toolbox.parked_reason,))
                        return FillStep("parked", cur, (toolbox.parked_reason,), calls)
                    after_auth = await page.snapshot()
                    if after_auth.auth or effective_auth_step(after_auth) != "none":
                        return FillStep("skipped", cur, ("AUTH_INCOMPLETE",), calls)
                    continue
                access = await self.account.access(site, candidate.personal_info.email or "", page)
                self._page_trace(
                    snapshot.fields, {}, {}, 0, 0, 0, 0, 0, set(),
                    extra=self._tool_trace_extra(auth_step, "account_ok" if access.ok else access.reason),
                    page_index=step,
                )
                if not access.ok:
                    return FillStep("skipped", cur, (access.reason,), calls)
                continue
            files = [f for f in snapshot.fields if f.kind == "file"]
            letters = [f for f in files if _LETTER.search(f.label)]
            resumes = [f for f in files if f not in letters and _RESUME.search(f.label)]
            if len(resumes) == 1 and not cur.uploaded:
                await page.upload(resumes[0].id, resume_path)
                cur = replace(cur, uploaded=True)
                if detect_challenge(await page.snapshot()):
                    return FillStep("captcha", replace(cur, phase="captcha"), (), calls)
            if len(letters) == 1 and letter_path and not cur.letter_sent:
                await page.upload(letters[0].id, letter_path)
                cur = replace(cur, letter_sent=True)
                if detect_challenge(await page.snapshot()):
                    return FillStep("captcha", replace(cur, phase="captcha"), (), calls)
            if self.tool_loop is None:
                route = await self.fill_page(job, page, resume_text=res_text, page_index=step)
                calls += 1
                after = await page.snapshot()
                if detect_challenge(after):
                    return FillStep("captcha", replace(cur, phase="captcha"), (), calls)
                if route.route != "continue":
                    return self._stopped(job, pair, cur, route, calls)
                filled.append(step)
                cur = replace(cur, filled_pages=tuple(filled))
                if route.manual or after.final:  # the next page cannot open with a field still empty
                    return self._final(cur, calls, _checklist(route.manual, after.final))
                await page.advance()
                continue
            route, stopped, already_advanced = await self._fill_form_with_tools(
                page=page, job=job, pair=pair, candidate=candidate, site=site,
                resume_context=res_text, posting=posting, cur=cur, calls=calls + 1, budget=budget,
            )  # fmt: skip
            calls += 1
            if stopped is not None:
                return stopped
            assert route is not None
            if route.route != "continue":
                return self._stopped(job, pair, cur, route, calls)
            if step not in filled:
                filled.append(step)
            cur = replace(cur, filled_pages=tuple(filled))
            if route.manual:
                return self._final(cur, calls, _checklist(route.manual, (await page.snapshot()).final))
            if already_advanced:
                continue
            after = await page.snapshot()
            if detect_challenge(after):
                return FillStep("captcha", replace(cur, phase="captcha"), (), calls)
            if after.final:
                return self._final(cur, calls)
            await page.advance()
        cur = replace(cur, page_index=MAX_PAGES)
        self._park(job, pair, MAX_PAGES, ("PAGE_LIMIT",))
        return FillStep("parked", cur, ("PAGE_LIMIT",), calls)

    def _routed(self, job: Job, pair: DocumentPair, cursor: FormCursor, route: PageRoute, calls: int) -> FillStep:
        if route.route == "continue":
            return self._final(cursor, calls, route.manual)
        return self._stopped(job, pair, cursor, route, calls)

    async def submit(self, page: PagePort, cursor: FormCursor) -> SubmitStep:
        """The one click: authorize, persist the attempt, click, confirm. A second call is refused by the gate."""
        if cursor.phase == "submitting":  # set only after the user approved (or review is off); never loosened here
            self.gate.grant(cursor.job_key)
        if not self.gate.dispatch(cursor.job_key):
            return SubmitStep("blocked", ("NOT_AUTHORIZED",))
        await page.submit()
        if not await page.submitted():
            return SubmitStep("unconfirmed")
        self.gate.confirm(cursor.job_key)
        return SubmitStep("applied")

    async def apply(
        self,
        job: Job,
        pair: DocumentPair,
        page: PagePort,
        resume_path: str,
        letter_path: str | None = None,
        *,
        resume_context: str | None = None,
    ) -> ApplyResult:
        """Facade over `fill` and `submit`: the callbacks answer the CAPTCHA pause and the final review."""
        step = await self.fill(
            page, job, pair, None, resume_path=resume_path, letter_path=letter_path, resume_context=resume_context
        )
        while step.status == "captcha":
            if not await self._captcha(page):
                return self._park(job, pair, step.cursor.page_index, ("CAPTCHA_TIMEOUT",))
            step = await self.fill(
                page,
                job,
                pair,
                step.cursor,
                resume_path=resume_path,
                letter_path=letter_path,
                resume_context=resume_context,
            )
        if step.manual:  # no open browser is handed over here, so nothing is clicked on an unfinished form
            return self._park(job, pair, step.cursor.page_index, tuple(f"ERROR:{name}" for name in step.manual))
        if step.status == "review":
            for _ in range(MAX_CHANGES + 1):
                rows = tuple((f.label, f.value) for f in (await page.snapshot()).fields if f.kind != "file")
                if await self.review(rows) == "submit":
                    break
                step = await self.fill(  # changes: back to filling, then review again
                    page,
                    job,
                    pair,
                    step.cursor,
                    resume_path=resume_path,
                    letter_path=letter_path,
                    recheck=True,
                    resume_context=resume_context,
                )
                if step.status != "review":
                    break
            else:
                return self._park(job, pair, step.cursor.page_index, ("REVIEW_LIMIT",))
        if step.status in ("parked", "skipped", "blocked"):
            return ApplyResult(step.status, step.reasons, step.details)
        done = await self.submit(page, replace(step.cursor, phase="submitting"))
        return ApplyResult(done.status, done.reasons)
