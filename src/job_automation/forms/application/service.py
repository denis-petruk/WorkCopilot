"""Fill, inspect, route and submit one posting. Python decides; one model call per page at most, for leftovers."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from functools import partial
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
from job_automation.forms.domain.page import AuthStepKind, FormField, PageSnapshot, detect_challenge
from job_automation.forms.domain.profile_answers import (
    PostingContext,
    ProfileFacts,
    Resolution,
    classify_question,
    is_ambiguous,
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
_SKIPPED_OUTCOMES: Final = {"secondary_mfa": "MFA", "sso_only": "SSO_ONLY"}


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
    llm_calls_left: int = POSTING_LLM_BUDGET  # the auth step, every page and the writer draw from it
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

    async def fill_page(
        self, job: Job, page: PagePort, posting: PostingContext | None = None, *, resume_text: str | None = None,
        page_index: int = 0,
    ) -> PageRoute:
        """Known values, resolver answers, then one model call for what remains; route from what the page holds."""
        candidate = self._candidate()
        posting = posting or self._posting_context(job)
        pre = await self._prefill_page(job, candidate, page, posting)
        fields = pre.snapshot.fields
        ask = [f for f in fields if pre.wanted.get(f.id) is None and f.id not in pre.owned and askable(f)]
        calls = accepted = dropped = corrected = 0
        if ask:
            answers, called = await self._model_answers(job, candidate, pre, ask, posting, resume_text)
            calls = int(called)
            accepted, dropped, corrected = await self._apply_answers(candidate, page, pre, ask, answers)
            if called and accepted == 0:
                self._empty[job.job_id] = self._empty.get(job.job_id, 0) + 1
        self._page_trace(
            fields, pre, asked=len(ask), calls=calls, accepted=accepted, dropped=dropped, corrected=corrected,
            page_index=page_index,
        )  # fmt: skip
        final_snap = await self._refill_newly_mounted(job, candidate, page, pre.wanted)
        return route_page(final_snap, pre.wanted, pre.refused, self._left or ())

    async def _apply_answers(
        self, candidate: Candidate, page: PagePort, pre: _Prefill, ask: Sequence[FormField], answers: dict[str, str]
    ) -> tuple[int, int, int]:
        """Fill the model's usable answers; return how many were accepted, dropped and corrected."""
        asked_ids = {f.id for f in ask}
        plain: dict[str, str] = {}
        for fid, text in answers.items():
            if fid in asked_ids and text.startswith("ERROR:"):
                pre.refused[fid] = text[6:]
            else:
                plain[fid] = text
        checked = validate_answers([*ask, *(f for f in pre.snapshot.fields if f.id in pre.owned)], plain, pre.owned)
        accepted = dropped = 0
        for item in ask:
            value = checked.accepted.get(item.id)
            if value is not None and len(value) <= MAX_ANSWER_CHARS and not invented_contact(value, candidate):
                await _fill(page, item, value, self._left)
                pre.wanted[item.id] = value
                accepted += 1
            elif item.id in plain or item.id in pre.refused:
                dropped += 1
        return accepted, dropped, len(checked.corrected)

    async def _model_answers(
        self, job: Job, candidate: Candidate, pre: _Prefill, ask: Sequence[FormField], posting: PostingContext,
        resume_text: str | None,
    ) -> tuple[dict[str, str], bool]:  # fmt: skip
        """One call per page fingerprint; memoized, capped after repeated empty results, errors keep Python answers."""
        key = (job.job_id, self._fingerprint(pre.snapshot.fields))
        if key in self._memo:
            pre.reasons.add("memo_hit")
            return self._memo[key], False
        if self._empty.get(job.job_id, 0) >= MAX_EMPTY_CALLS:
            pre.reasons.add("empty_budget")
            return {}, False
        request = self._form_request(job, candidate, pre.snapshot.fields, ask, posting, resume_text)
        try:
            answers = await self.port.answer(request)
        except LLMError:
            pre.reasons.add("llm_error")
            answers = {}
        self._memo[key] = answers
        return answers, True

    def _form_request(
        self, job: Job, candidate: Candidate, fields: Sequence[FormField], ask: Sequence[FormField],
        posting: PostingContext, resume_text: str | None,
    ) -> FormRequest:  # fmt: skip
        """What the model sees: no hard-PII field, and evidence and résumé text with identifiers redacted."""
        asked_ids = {f.id for f in ask}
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
        return FormRequest(
            job_id=job.job_id, title=job.posting.title, company=job.posting.company,
            fields=tuple(
                AskField(id=f.id, label=f.label, kind=f.kind, options=f.options, required=f.required) for f in ask
            ),
            evidence=redact_hard_pii(select_evidence(candidate, terms).model_text())[0],
            page_fields=page_fields,
            resume_text=redact_hard_pii(resume_text or select_evidence(candidate, (*terms, *labels)).model_text())[0],
            posting=posting,
        )  # fmt: skip

    def _page_trace(
        self, fields: Sequence[FormField], pre: _Prefill | None = None, *, asked: int = 0, calls: int = 0,
        accepted: int = 0, dropped: int = 0, corrected: int = 0, extra: Mapping[str, str] | None = None,
        page_index: int = 0, action: str = "fill", reason: str = "",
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
            "dropped": str(dropped), "option_corrected": str(corrected),
            "pronoun_asked": str(pre.pronoun_asked), "reasons": ",".join(sorted(pre.reasons)),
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

    def _park_step(self, run: _Filling, reasons: tuple[str, ...], details: tuple[str, ...] = ()) -> FillStep:
        self._park(run.job, run.pair, run.cursor.page_index, reasons)
        return FillStep("parked", run.cursor, reasons, run.calls, details)

    async def _solve_captcha(self, page: PagePort) -> bool:
        """Whole run frozen for the human; only confirmed site success resumes, anything unclear stays paused."""
        while await self.pause("CAPTCHA"):
            if await page.captcha_status() == "success":
                return True
        return False

    def _final(self, run: _Filling, manual: tuple[str, ...] = ()) -> FillStep:
        """The last page is filled: user review when the gate asks for it, else the automatic click. A form with
        fields left for the owner is always theirs to review."""
        if manual or self.gate.reviewing():
            return FillStep("review", replace(run.cursor, phase="review"), (), run.calls, manual=manual)
        return FillStep("auto_submit", replace(run.cursor, phase="submitting"), (), run.calls)

    def _routed(self, run: _Filling, route: PageRoute) -> FillStep:
        if route.route == "continue":
            return self._final(run, route.manual)
        return self._park_step(run, route.reasons)

    @staticmethod
    def _tool_trace_extra(
        auth_step: str, outcome_status: str, refusals: int = 0, hidden_skipped: int = 0, drafted: int = 0
    ) -> dict[str, str]:
        return {
            "auth_step": auth_step, "form_tool_outcome": outcome_status, "protected_refusals": str(refusals),
            "hidden_password_skipped": str(hidden_skipped), "open_drafted": str(drafted),
        }  # fmt: skip

    def _loop_trace_extra(self, auth_step: str, outcome: FormToolLoopOutcome, toolbox: FormToolbox) -> dict[str, str]:
        return self._tool_trace_extra(
            auth_step, outcome.status, max(outcome.protected_refusals, toolbox.protected_refusals),
            toolbox.hidden_password_skipped, max(outcome.open_drafted, toolbox.open_drafted),
        )  # fmt: skip

    async def _run_tool_loop(self, run: _Filling) -> tuple[FormToolLoopOutcome, FormToolbox]:
        assert self.tool_loop is not None
        vault = SecretVault()
        account, job = self.account, run.job
        toolbox = FormToolbox(
            site=run.site,
            page=run.page,
            candidate=run.candidate,
            accounts=account.accounts if account is not None else None,
            keys=account.keys if account is not None else None,
            mail=account.mail if account is not None else None,
            open_writer=self.open_writer,
            vault=vault,
            posting_title=job.posting.title,
            company=job.posting.company,
            resume_context=run.resume_text,
            pause=account.pause if account is not None else self.pause,
            answers=self.answers,
            posting=run.posting,
            job_id=job.job_id,
            hand_over=self.hand_over,
        )
        reserve = 1 if self.open_writer is not None else 0  # the page's single writer call is outside the loop count
        base = FormToolLoopRequest(site=run.site, posting_title=job.posting.title, company=job.posting.company)
        req = base.model_copy(update={"max_llm_calls": min(base.max_llm_calls, run.llm_calls_left - reserve)})
        try:
            outcome = await self.tool_loop.run(req, toolbox)
        finally:
            vault.clear()
        run.llm_calls_left = max(0, run.llm_calls_left - outcome.llm_calls_used - toolbox.writer_calls)
        return outcome, toolbox

    def _outcome_stop(self, run: _Filling, outcome: FormToolLoopOutcome) -> FillStep | None:
        """The step a tool-loop outcome forces, or None when filling goes on."""
        status = outcome.status
        if status == "captcha":
            return run.captcha()
        if status in _SKIPPED_OUTCOMES:
            return run.skipped(_SKIPPED_OUTCOMES[status])
        if status == "auth_failed":
            return run.skipped(outcome.reason_code or "AUTH_FAILED")
        if status == "budget_exhausted":
            return self._park_step(run, ("TOOL_BUDGET_EXHAUSTED",))
        if status == "unresolvable_field":
            return self._park_step(run, (outcome.reason_code or "UNRESOLVABLE_FIELD",))
        return None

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
            extra = self._tool_trace_extra("none", "deterministic")
            self._page_trace(prefilled.fields, pre, extra=extra, page_index=index)
            return route_page(prefilled, pre.wanted, pre.refused, self._left or ()), False

        try:
            outcome, toolbox = await self._run_tool_loop(run)
        except LLMError:
            return self._park_step(run, ("LLM_ERROR",))

        extra = self._loop_trace_extra(toolbox.last_auth_step, outcome, toolbox)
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
        stopped = self._outcome_stop(run, outcome)
        if stopped is None and toolbox.parked_reason is not None:
            return self._park_step(run, (toolbox.parked_reason,))
        return stopped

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
        candidate = self._candidate()
        self.repository.begin_posting(job.job_id)
        res_text = without_contact_header(resume_context if resume_context is not None else pair.resume.text)
        if pair.resume.basis != candidate.review_stamp:  # written before the last résumé check: never sent
            res_text = ""
        run = _Filling(
            page, job, pair, candidate, self._posting_context(job),
            cursor or FormCursor(job.job_id, 0, (), "open", None), res_text, resume_path, letter_path,
        )  # fmt: skip
        if recheck:
            return await self._recheck(run)
        guard = _StuckGuard()
        for index in range(run.cursor.page_index, MAX_PAGES):  # A CAPTCHA does not advance the application page.
            run.cursor = replace(run.cursor, page_index=index, phase="filling")
            step = await self._visit_page(run, guard)
            if step is not None:
                return step
        run.cursor = replace(run.cursor, page_index=MAX_PAGES)
        return self._park_step(run, ("PAGE_LIMIT",))

    async def _recheck(self, run: _Filling) -> FillStep:
        """Changes requested at the final review: the current page only, once."""
        if await run.challenged():
            return run.captcha()
        run.calls = 1
        if self.tool_loop is None:
            route = await self.fill_page(run.job, run.page, resume_text=run.resume_text)
            return run.captcha() if await run.challenged() else self._routed(run, route)
        result = await self._fill_form_with_tools(run)
        return result if isinstance(result, FillStep) else self._routed(run, result[0])

    async def _visit_page(self, run: _Filling, guard: _StuckGuard) -> FillStep | None:
        """Work on the page now shown; None means read the page again."""
        snapshot = await run.page.snapshot()
        if detect_challenge(snapshot):
            return run.captcha()
        if guard.stuck(snapshot):
            return self._park_stuck(run, snapshot)
        auth_step = effective_auth_step(snapshot)
        if snapshot.auth or auth_step != "none":
            return await self._authenticate(run, snapshot, auth_step)
        if await self._upload_documents(run, snapshot):
            return run.captcha()
        return await (self._direct_page(run) if self.tool_loop is None else self._tool_page(run))

    def _park_stuck(self, run: _Filling, snapshot: PageSnapshot) -> FillStep:
        index = run.cursor.page_index
        reason = "cookie_blocked" if snapshot.cookie_banner_survived else "stuck_no_progress"
        detail = f"page={index} fields={len(snapshot.fields)} action=none reason={reason}"
        self._page_trace(snapshot.fields, extra={"guard": "stuck"}, page_index=index, action="none", reason=reason)
        return self._park_step(run, (reason,), (detail,))

    async def _authenticate(self, run: _Filling, snapshot: PageSnapshot, auth_step: AuthStepKind) -> FillStep | None:
        """Get past a sign-in or registration page; None means it may be behind us."""
        index = run.cursor.page_index
        if auth_step in _SKIPPED_OUTCOMES:
            extra = self._tool_trace_extra(auth_step, auth_step)
            self._page_trace(snapshot.fields, extra=extra, page_index=index)
            return run.skipped(_SKIPPED_OUTCOMES[auth_step])
        if self.account is None:
            return run.skipped("ACCOUNT_REQUIRED")
        if self.tool_loop is not None and snapshot.auth_controls:
            return await self._authenticate_with_tools(run, snapshot, auth_step)
        access = await self.account.access(run.site, run.candidate.personal_info.email or "", run.page)
        extra = self._tool_trace_extra(auth_step, "account_ok" if access.ok else access.reason)
        self._page_trace(snapshot.fields, extra=extra, page_index=index)
        return None if access.ok else run.skipped(access.reason)

    async def _authenticate_with_tools(
        self, run: _Filling, snapshot: PageSnapshot, auth_step: AuthStepKind
    ) -> FillStep | None:
        try:
            outcome, toolbox = await self._run_tool_loop(run)
        except LLMError:
            return self._park_step(run, ("LLM_ERROR",))
        seen = toolbox.last_auth_step if toolbox.last_auth_step != "none" else auth_step
        self._page_trace(
            snapshot.fields, calls=outcome.llm_calls_used, extra=self._loop_trace_extra(seen, outcome, toolbox),
            page_index=run.cursor.page_index,
        )  # fmt: skip
        stopped = self._outcome_stop(run, outcome)
        if stopped is not None:
            return stopped
        if toolbox.parked_reason is not None:
            return self._park_step(run, (toolbox.parked_reason,))
        after = await run.page.snapshot()
        if after.auth or effective_auth_step(after) != "none":
            return run.skipped("AUTH_INCOMPLETE")
        return None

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

    async def _direct_page(self, run: _Filling) -> FillStep | None:
        """Fill one page without the tool loop and move on."""
        route = await self.fill_page(run.job, run.page, resume_text=run.resume_text, page_index=run.cursor.page_index)
        run.calls += 1
        after = await run.page.snapshot()
        if detect_challenge(after):
            return run.captcha()
        if route.route != "continue":
            return self._park_step(run, route.reasons)
        run.mark_filled()
        if route.manual or after.final:  # the next page cannot open with a field still empty
            return self._final(run, _checklist(route.manual, after.final))
        await run.page.advance()
        return None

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
        refill = partial(
            self.fill, page, job, pair,
            resume_path=resume_path, letter_path=letter_path, resume_context=resume_context,
        )  # fmt: skip
        step = await refill(None)
        while step.status == "captcha":
            if not await self._solve_captcha(page):
                return self._park(job, pair, step.cursor.page_index, ("CAPTCHA_TIMEOUT",))
            step = await refill(step.cursor)
        if step.manual:  # no open browser is handed over here, so nothing is clicked on an unfinished form
            return self._park(job, pair, step.cursor.page_index, tuple(f"ERROR:{name}" for name in step.manual))
        if step.status == "review":
            for _ in range(MAX_CHANGES + 1):
                rows = tuple((f.label, f.value) for f in (await page.snapshot()).fields if f.kind != "file")
                if await self.review(rows) == "submit":
                    break
                step = await refill(step.cursor, recheck=True)  # changes: back to filling, then review again
                if step.status != "review":
                    break
            else:
                return self._park(job, pair, step.cursor.page_index, ("REVIEW_LIMIT",))
        if step.status in ("parked", "skipped", "blocked"):
            return ApplyResult(step.status, step.reasons, step.details)
        done = await self.submit(page, replace(step.cursor, phase="submitting"))
        return ApplyResult(done.status, done.reasons)
